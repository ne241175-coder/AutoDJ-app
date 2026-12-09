"""画面（☰ → 曲を追加）から曲を足す。

基本は手元の音源ファイル（mp3・m4a・wav・flac など。submit_file）。mp3 以外は ffmpeg で mp3 にする。
ファイルに埋め込まれた曲名・アーティスト・ジャケットがあれば使う。

YouTube・Spotify・Apple Music のリンク（submit / lookup）は、設定で「リンクからの追加」を有効にしたときだけ
使える（settings.require_link_import）。Spotify / Apple Music の曲のリンクも使える。

Spotify / Apple Music のリンクは musiclink で「曲名・アーティスト・長さ・ジャケット」を読み、
YouTube の同じ音源（長さ ±4秒）を探してから、YouTube と同じ流れで取り込む。ジャケットは公式の画像を
data/jackets/曲名.jpg に保存する（すでにあれば上書きしない）。

URL を受け取ったら、裏で ダウンロード → DB に登録 → 解析 → （指定があれば）ルートに追加 まで進める。
1曲ずつ順番に処理し、進み具合は jobs() で画面に返す。

DB に入るもの
  tracks         曲（シートの曲と同じ「sheet」セットに入れるので、analyze --set sheet などもそのまま使える）
  routes         画面で足した「1曲目 → 2曲目 → 3曲目」
  downloads.csv  この曲はこの動画（status=manual。あとで sheet-fetch しても選び直さない）

注意: YouTube からのダウンロードは個人利用の範囲で、著作権と YouTube の規約に従って行うこと。
"""
import hashlib
import json
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid

import urllib.request

from . import musiclink, settings
from .config import ANALYSIS_DIR, AUDIO_DIR, DATA_DIR
from .db import add_route, connect, get_or_create_set, rename_in_routes
from .fetch_songs import record_choice, video_id_from
from .ingest import _register, _ydl_opts

SET_NAME = "sheet"
KEEP_JOBS = 30          # 画面に返す、終わった仕事の数
JACKET_DIR = DATA_DIR / "jackets"   # app.py と同じ場所（曲名.jpg）


# ---------- 動画の情報から曲名を推測する ----------
_BRACKETS = r"[【\[［(（<〈][^】\]］)）>〉]*[】\]］)）>〉]"
_NOISE = re.compile(r"(official|music\s*video|lyric|lyrics|audio|video|\bmv\b|\bm/v\b|公式|歌詞|full|ver\.?|"
                    r"version|hd|4k|live|teaser|short)", re.I)


# 「」『』 と、K-POP によくある ‘’ “” ""（' は SOUL'd IN などの名前に入るので使わない）
_QUOTED = r"[「『‘“\"](.+?)[」』’”\"]"


def _clean_artist(s):
    s = re.sub(r"\s*-\s*Topic$", "", s or "")
    s = re.sub(r"(?i)\s*(official\s*(youtube)?\s*(channel)?|オフィシャル\s*(チャンネル)?|公式\s*(チャンネル)?|"
               r"channel|vevo)\s*$", "", s)
    return s.strip(" -_・")


def _norm(s):
    return re.sub(r"[\s・.\-_'’]", "", s or "").lower()


def guess_title(info):
    """yt-dlp の情報 → (曲名, アーティスト)。外れることもあるので画面で直せるようにしておく"""
    channel = info.get("channel") or info.get("uploader") or ""
    artist = _clean_artist(info.get("artist") or info.get("creator") or channel)
    if info.get("track"):                     # 音楽として登録された動画（Topic など）は曲名が付いている
        return info["track"].strip(), artist.split(",")[0].strip()
    t = info.get("title") or ""
    m = re.search(_QUOTED, t)                 # 米田玄人 MV「RUNNER」 / WHITEBLUE - ‘DASH’ M/V / THRICE "What is Time?" M/V
    if m:
        before = re.sub(r"(?i)(【[^】]*】|\bmv\b|\bm/v\b|music\s*video)", "", t[:m.start()]).strip(" -–—/／|｜")
        return m.group(1).strip(), before or artist
    # 【MV】 [Official Music Video] (Lyric Video) などを外す
    t = re.sub(_BRACKETS, lambda x: "" if _NOISE.search(x.group(0)) or len(x.group(0)) <= 4 else x.group(0), t)
    t = re.sub(r"(?i)\b(official\s+)?(music\s+video|lyric\s+video|m/v|mv|audio)\b", "", t).strip(" -–—/／|｜")
    parts = [p.strip() for p in re.split(r"\s+[-–—/／|｜]\s+|\s*[／｜]\s*", t) if p.strip()]
    if len(parts) >= 2:
        # 「アーティスト - 曲名」でも「曲名 / アーティスト」でも、チャンネル名と一致しない方を曲名にする
        same = [_norm(p) and (_norm(p) in _norm(channel) or _norm(channel) in _norm(p) or _norm(p) == _norm(artist))
                for p in parts]
        if any(same) and not all(same):
            i = same.index(True)
            title = next(p for p, s in zip(parts, same) if not s)
            return title, parts[i] if not artist else artist
        return parts[-1], artist or parts[0]
    return t.strip() or (info.get("title") or "").strip(), artist


# ---------- yt-dlp（テストでは差し替える） ----------
def _info(vid):
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}) as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)


def _download(vid, hook):
    import yt_dlp
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg が見つかりません。macOS なら `brew install ffmpeg` を実行してください。")
    opts = _ydl_opts(AUDIO_DIR, False)
    opts["progress_hooks"] = [hook]
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)


def _analyze(tid, con):
    from .library import analyze_track
    return analyze_track(tid, con=con, force=True)


# Spotify / Apple Music のリンク → YouTube の動画（調べた結果は覚えておき、追加のときに使い回す）
_resolved = {}


def _resolve_link(url):
    key = url.strip()
    if key not in _resolved:
        _resolved[key] = musiclink.resolve(key)
    return _resolved[key]


def _source(url):
    """URL → (YouTube の動画ID, Spotify/Apple Music の曲の情報 か None)"""
    if musiclink.service_of(url):
        r = _resolve_link(url)
        return r["video"]["id"], r["song"]
    return video_id_from(url), None


def _lookup_collection(url):
    """アルバム・プレイリスト → 曲の一覧（取り込み済みの曲名には印）。YouTube の検索は追加したあと1曲ずつ"""
    c = musiclink.collection(url)
    have = {r["title"] for r in connect().execute("SELECT title FROM tracks")}
    return {"collection": {"service": c["service"], "name": musiclink.SERVICE_JA[c["service"]], "kind": c["kind"],
                           "title": c["name"], "artwork": c["artwork"], "count": len(c["tracks"])},
            "tracks": [dict(t, existing=t["title"] in have) for t in c["tracks"]]}


def lookup(url):
    """URL の動画を調べて、曲名・アーティストの候補と、すでに取り込み済みかを返す（ダウンロードはしない）
    Spotify / Apple Music のリンクなら、曲名・アーティストはそちらの情報（正確）を使い、見つけた動画も返す"""
    settings.require_link_import()
    song = None
    if musiclink.is_collection(url):
        return _lookup_collection(url)
    if musiclink.service_of(url):
        r = _resolve_link(url)
        song, info = r["song"], r["video"]
        vid = info["id"]
        title, artist = song["title"], song["artist"]
    else:
        vid = video_id_from(url)
        try:
            info = _info(vid)
        except Exception as e:
            raise RuntimeError(f"動画の情報を取れませんでした: {_first_line(e)}") from e
        title, artist = guess_title(info)
    row = connect().execute("SELECT id, title FROM tracks WHERE source_id=?", (f"yt:{vid}",)).fetchone()
    from .genreguess import suggest
    return {"genre_suggest": suggest(tag=(song or {}).get("genre"), artist=artist)["items"][:5],
            "video_id": vid, "video_title": info.get("title") or "", "channel": info.get("channel") or info.get("uploader") or "",
            "duration": info.get("duration"), "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "title": title, "artist": artist,
            "source": {"service": song["service"], "name": musiclink.SERVICE_JA[song["service"]], "url": song["url"],
                       "title": song["title"], "artist": song["artist"], "duration": song["duration"],
                       "artwork": song["artwork"], "genre": song.get("genre") or ""} if song else None,
            "existing": {"id": row["id"], "title": row["title"]} if row else None}


# ---------- 仕事（1曲分）の管理 ----------
_jobs = {}
_lock = threading.Lock()
_queue = queue.Queue()
_worker = None


def _first_line(e):
    return (str(e).strip().splitlines() or [type(e).__name__])[0][:200]


def _public(j):
    out = {k: j[k] for k in ("id", "video_id", "title", "artist", "route", "stage", "progress", "message",
                             "track_id", "error", "created", "finished")}
    out["genres"] = j.get("genres") or []
    out["genre_suggest"] = j.get("genre_suggest") or []
    return out


def jobs():
    with _lock:
        out = sorted(_jobs.values(), key=lambda j: j["created"], reverse=True)
        return [_public(j) for j in out]


def _set(job, **kw):
    with _lock:
        job.update(kw)


def _check(title, route):
    title = (title or "").strip()
    if not title:
        raise ValueError("曲名を入れてください")
    if route is not None:
        route = [str(x or "").strip() for x in route]
        if len(route) != 3 or not all(route) or len(set(route)) != 3 or title not in route:
            raise ValueError("ルートは、この曲を含めて3曲とも別々に選んでください")
    return title, route


def _enqueue(fields, run_now, same=None):
    """仕事を登録して、順番待ちに入れる（same(j) が真の処理中の仕事があれば、それを返す）"""
    with _lock:
        for j in _jobs.values():
            if same and same(j) and j["stage"] not in ("done", "error"):
                return _public(j)
        job = {"id": uuid.uuid4().hex[:8], "video_id": None, "stage": "queued", "progress": 0.0, "message": "順番待ち",
               "track_id": None, "error": None, "created": time.time(), "finished": None, "artwork": None, **fields}
        _jobs[job["id"]] = job
        done = sorted((j for j in _jobs.values() if j["stage"] in ("done", "error")), key=lambda j: j["created"])
        for j in done[:-KEEP_JOBS]:
            _jobs.pop(j["id"], None)
    if run_now:
        run(job)
        return _public(job)
    _queue.put(job["id"])
    _ensure_worker()
    return _public(job)


def submit(url, title, artist=None, route=None, run_now=False, genres=None):
    """リンクから足す仕事を受け付ける。run_now=True ならその場で最後まで実行する（コマンドやテスト用）
    url は YouTube の URL・動画ID、または Spotify / Apple Music の曲のリンク"""
    settings.require_link_import()
    try:
        vid, song = _source(url)
    except RuntimeError as e:
        raise ValueError(str(e)) from e
    title, route = _check(title, route)
    return _enqueue({"video_id": vid, "title": title, "artist": (artist or "").strip() or None, "route": route,
                     "genres": _genres(genres), "tag_genre": (song or {}).get("genre") or "",
                     "artwork": song["artwork"] if song else None}, run_now, same=lambda j: j["video_id"] == vid)


def submit_many(tracks, run_now=False):
    """アルバム・プレイリストの曲をまとめて受け付ける。tracks = [{"url": 曲のリンク, "title", "artist"}]
    YouTube の同じ音源を探すのは、順番が来てから1曲ずつ（受け付けはすぐ終わる）"""
    settings.require_link_import()
    if not tracks:
        raise ValueError("追加する曲を選んでください")
    out = []
    for t in tracks:
        url = (t.get("url") or "").strip()
        if not musiclink.service_of(url) or musiclink.is_collection(url):
            raise ValueError(f"曲のリンクではありません: {url}")
        title, _ = _check(t.get("title"), None)
        out.append(_enqueue({"link": url, "title": title, "artist": (t.get("artist") or "").strip() or None, "route": None},
                            run_now, same=lambda j, u=url: j.get("link") == u))
    return out


# ---------- 手元のファイル ----------
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".aif", ".aiff", ".ogg", ".opus")
INCOMING = "incoming"     # 画面から受け取ったファイルを、取り込むまで置く場所（AUDIO_DIR の下）


def _ffprobe(path):
    """埋め込みの曲名・アーティスト・長さ。ffprobe が無い・読めないときは {}"""
    if not shutil.which("ffprobe"):
        return {}
    try:
        out = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
                             capture_output=True, text=True, timeout=30).stdout
        fmt = json.loads(out or "{}").get("format") or {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    dur = fmt.get("duration")
    return {"title": (tags.get("title") or "").strip(), "artist": (tags.get("artist") or tags.get("album_artist") or "").strip(),
            "genre": (tags.get("genre") or "").strip(), "duration": float(dur) if dur else None}


def genre_tag(path):
    """ファイルに埋め込まれたジャンル（無ければ ""）"""
    return _ffprobe(path).get("genre") or ""


def _genres(genres):
    """画面・コマンドから来たジャンル（リスト or "Rock, Funk"）→ リスト"""
    from .bridges import split_genres
    gs = split_genres(genres)
    if any(len(g) > 30 for g in gs):
        raise ValueError("ジャンル名が長すぎます（30 文字まで）")
    return gs[:5]


def guess_from_file(path, filename=None):
    """(曲名, アーティスト)。埋め込みの情報 → なければファイル名（「アーティスト - 曲名.mp3」なら分ける）"""
    tags = _ffprobe(path)
    if tags.get("title"):
        return tags["title"], tags.get("artist") or None
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", filename or str(path).rsplit("/", 1)[-1])
    stem = re.sub(r"^\d{1,2}[\s._-]+", "", stem).strip()       # 「01 曲名」のトラック番号
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", stem, maxsplit=1)]
    if len(parts) == 2 and all(parts):
        return parts[1], parts[0]
    return stem, tags.get("artist") or None


def file_hash(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def submit_file(path, title=None, artist=None, route=None, run_now=False, filename=None, keep=True, genres=None):
    """手元の音源ファイルを足す仕事を受け付ける。keep=False なら、取り込んだあと元のファイルを消す（画面から受け取った一時ファイル）"""
    from pathlib import Path
    path = Path(path)
    name = filename or path.name
    if not path.exists():
        raise ValueError(f"ファイルがありません: {path}")
    if Path(name).suffix.lower() not in AUDIO_EXT:
        raise ValueError(f"音源ファイル（{' '.join(AUDIO_EXT)}）を選んでください")
    if not title:
        title, guessed = guess_from_file(path, name)
        artist = artist or guessed
    title, route = _check(title, route)
    sid = f"file:{file_hash(path)}"
    return _enqueue({"source_id": sid, "file": str(path), "filename": name, "keep_file": keep, "tag_genre": genre_tag(path),
                     "title": title, "artist": (artist or "").strip() or None, "route": route, "genres": _genres(genres)},
                    run_now, same=lambda j: j.get("source_id") == sid)


def _to_mp3(src, dest):
    """mp3 はそのまま写す。それ以外は ffmpeg で mp3（320k）にする"""
    if str(src).lower().endswith(".mp3"):
        shutil.copyfile(src, dest)
        return
    if not shutil.which("ffmpeg"):
        raise RuntimeError("mp3 以外のファイルには ffmpeg が要ります。macOS なら `brew install ffmpeg` を実行してください。")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-c:a", "libmp3lame", "-b:a", "320k", str(dest)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not dest.exists():
        raise RuntimeError(f"mp3 にできませんでした: {(r.stderr or '').strip()[:200]}")


def _embedded_jacket(src, title):
    """ファイルに埋め込まれたジャケットを data/jackets/曲名.jpg に（無ければ何もしない）"""
    if not shutil.which("ffmpeg") or _has_jacket(title):
        return None
    JACKET_DIR.mkdir(parents=True, exist_ok=True)
    out = _jacket_path(title)
    subprocess.run(["ffmpeg", "-y", "-v", "quiet", "-i", str(src), "-an", "-frames:v", "1", str(out)],
                   capture_output=True, timeout=60)
    if out.exists() and out.stat().st_size > 0:
        return out
    out.unlink(missing_ok=True)
    return None


def _ensure_worker():
    global _worker
    with _lock:
        if _worker and _worker.is_alive():
            return
        _worker = threading.Thread(target=_loop, name="autodj-add", daemon=True)
        _worker.start()


def _loop():
    while True:
        jid = _queue.get()
        job = _jobs.get(jid)
        if job:
            run(job)
        _queue.task_done()


def _replace_same_title(con, title, source_id):
    """同じ曲名で別の動画が入っていたら消す（曲名は1曲につき1つ。動画を選び直したとき用）"""
    olds = con.execute("SELECT id, source_id FROM tracks WHERE title=? AND COALESCE(source_id,'')<>?",
                       (title, source_id)).fetchall()
    for o in olds:
        con.execute("DELETE FROM tracks WHERE id=?", (o["id"],))
        for p in (ANALYSIS_DIR / f"{o['id']}.json", ANALYSIS_DIR / f"{o['id']}.wave.json"):
            if p.exists():
                p.unlink()
    con.commit()
    return len(olds)


def _jacket_path(title):
    return JACKET_DIR / (re.sub(r'[\\/:*?"<>|]', "_", title) + ".jpg")


def _has_jacket(title):
    return any((JACKET_DIR / f"{n}{ext}").exists() for n in {title, _jacket_path(title).stem}
               for ext in (".jpg", ".jpeg", ".png", ".webp"))


def _fetch_image(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": musiclink.UA}), timeout=10) as r:
        return r.read()


def save_jacket(title, url):
    """公式のジャケットを data/jackets/曲名.jpg に保存（同じ名前の画像がすでにあれば何もしない）"""
    if not url or _has_jacket(title):
        return None
    data = _fetch_image(url)
    JACKET_DIR.mkdir(parents=True, exist_ok=True)
    p = _jacket_path(title)
    p.write_bytes(data)
    return p


def _import_file(job, con):
    """手元のファイル → data/audio/file_<hash>.mp3。戻り値: (path, source_id, 元の情報, 既存の行)"""
    sid = job["source_id"]
    path = AUDIO_DIR / f"file_{sid[5:]}.mp3"
    row = con.execute("SELECT * FROM tracks WHERE source_id=?", (sid,)).fetchone()
    if row and path.exists():
        _set(job, stage="import", progress=1.0, message="取り込み済みの音源を使います")
    else:
        _set(job, stage="import", progress=0.0, message="ファイルを読み込み中")
        AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        _to_mp3(job["file"], path)
        _set(job, progress=1.0)
    try:
        _embedded_jacket(job["file"], job["title"])
    except (OSError, subprocess.SubprocessError):
        pass
    info = {"duration": _ffprobe(path).get("duration"), "title": job.get("filename")}
    return path, sid, info, row


def run(job):
    """（ダウンロード or ファイルの読み込み）→ 登録 → 解析 → ルート。失敗したら stage=error と理由を残す"""
    con = connect()
    try:
        if job.get("link") and not job["video_id"]:      # まとめて追加した曲: ここで YouTube の同じ音源を探す
            _set(job, stage="search", progress=0.0, message="YouTube で同じ音源を探しています")
            r = _resolve_link(job["link"])
            _set(job, video_id=r["video"]["id"], artwork=job.get("artwork") or r["song"]["artwork"],
                 tag_genre=r["song"].get("genre") or "")
        vid = job["video_id"]
        sid = f"yt:{vid}"
        if job.get("file"):
            try:
                path, sid, info, row = _import_file(job, con)
            finally:
                if not job.get("keep_file", True):
                    from pathlib import Path
                    Path(job["file"]).unlink(missing_ok=True)   # 画面から受け取った一時ファイル
            return _finish(job, con, path, sid, info, row, url=None)
        path = AUDIO_DIR / f"{vid}.mp3"
        row = con.execute("SELECT * FROM tracks WHERE source_id=?", (sid,)).fetchone()
        info = {}
        if row and path.exists():
            _set(job, stage="download", progress=1.0, message="取り込み済みの音源を使います")
        else:
            _set(job, stage="download", progress=0.0, message="ダウンロード中")

            def hook(d):
                if d.get("status") == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate")
                    if total:
                        _set(job, progress=min(0.99, d.get("downloaded_bytes", 0) / total))
                elif d.get("status") == "finished":
                    _set(job, progress=1.0, message="mp3 に変換中")
            info = _download(vid, hook) or {}
            if not path.exists():
                raise RuntimeError("mp3 ができませんでした（ffmpeg を確認してください）")
        return _finish(job, con, path, sid, info, row, url=f"https://www.youtube.com/watch?v={vid}")
    except Exception as e:                      # 画面に理由を出す
        _set(job, stage="error", error=_first_line(e), message="失敗しました", finished=time.time())
        con.close()
        return job


def _finish(job, con, path, sid, info, row, url):
    """登録 → 解析 → ルート（YouTube・ファイル共通）"""
    title = job["title"]
    try:

        # ---- DB に登録（同じ曲名の古い動画は置き換え、同じ動画が別の曲名なら名前を付け替える）
        _set(job, stage="register", message="DB に登録中")
        replaced = _replace_same_title(con, title, sid)
        set_id = get_or_create_set(con, SET_NAME)
        old_title = row["title"] if row else None
        tid, _ = _register(con, title=title, artist=job["artist"], url=url,
                           # ジャンルは画面で選んだもの（下で付ける）。勝手には付けない。取り込み済みの曲は元のまま
                           source_id=sid, path=path, genres=[g for g in (row["genre"] if row else "").split(",") if g],
                           set_id=set_id,
                           duration=info.get("duration") or (row["duration"] if row else None))
        con.execute("UPDATE tracks SET title=?, artist=COALESCE(?, artist), file_path=? WHERE id=?",
                    (title, job["artist"], str(path), tid))
        con.commit()
        rename_in_routes(con, old_title, title)
        if job["video_id"]:
            try:
                record_choice(title, job["video_id"], title=info.get("title") or "(画面で追加)", duration=info.get("duration") or "")
            except OSError:
                pass                           # 記録できなくても曲は使える
        _set(job, track_id=tid)
        if job.get("genres"):
            from .bridges import set_genres
            set_genres(tid, job["genres"], con)
        if job.get("artwork"):
            try:
                save_jacket(title, job["artwork"])
            except OSError:
                pass                           # ジャケットが取れなくても曲は使える（動画のサムネイルになる）

        # ---- 解析（1曲20秒くらい）
        _set(job, stage="analyze", progress=0.0, message="解析中（BPM・キー・構成）")
        t0 = time.time()
        res = _analyze(tid, con)

        # ---- ルート
        if job["route"]:
            add_route(con, job["route"])
        msg = f"追加しました（{res['tempo']['bpm']} BPM / {res['key']['name']}・解析 {time.time() - t0:.0f}秒）"
        if replaced:
            msg += "。前の音源と置き換えました"
        # ジャンルが無ければ、おすすめを出しておく（画面で押すと付く）
        from .bridges import track_genres
        if not track_genres(con).get(tid, {}).get("genres"):
            try:
                from .genreguess import suggest
                _set(job, genre_suggest=suggest(tid, con, tag=job.get("tag_genre"), artist=job["artist"])["items"][:5])
                msg += "。ジャンルはまだ付いていません"
            except Exception:
                pass                           # おすすめが出せなくても曲は使える
        _set(job, stage="done", progress=1.0, message=msg, finished=time.time())
        from . import sheetpush
        sheetpush.push_soon()              # シートの曲リストにも書き足す（設定してあれば）
    except Exception as e:                      # 画面に理由を出す
        _set(job, stage="error", error=_first_line(e), message="失敗しました", finished=time.time())
    finally:
        con.close()
    return job
