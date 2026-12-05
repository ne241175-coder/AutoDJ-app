"""Googleスプレッドシート（曲リスト・構成入力）の取り込み。

- 構成入力: 曲ごとのセクション（イントロ/A/B/サビ…）と開始秒 → 手付けの構造（正解データ兼・再生計画の材料）
- 曲リスト: ルート曲 → 中間曲 → 曲名 の流れと、つなぎメモ（例「1:28→1:07」）→ つなぎ秒数

使うシートは data/settings.json（画面の「☰ → 設定」）で指定する。指定しなければシートは使わない。
シートは「リンクを知っている全員が閲覧可」にしておけば CSV で直接取得できる。
取得できない場合は、各タブを「ファイル → ダウンロード → CSV」で data/sheet/ に置けばよい。
"""
import csv
import io
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from .config import DATA_DIR

SHEET_DIR = DATA_DIR / "sheet"
# どのシートのどのタブを読むかは settings（data/settings.json）で決める。
#   曲リスト     sheet_id の songs_gid タブ（ルート曲 → 中間曲 → 曲名）、videos_gid タブ（曲名 → 動画URL。任意）
#   構成入力     structure_sheet_id の structure_gid タブ、team_songs_gid タブ（曲名・ジャンル・YouTube。任意）
OPTIONAL_TABS = {"videos", "team_songs"}   # 無くても動く

# ラベル → 大分類（推薦や計画で使う）
ROLE = {
    "イントロ": "intro", "A": "verse", "B": "prechorus", "Cメロ": "bridge",
    "サビ": "chorus", "落ちサビ": "chorus_drop", "間奏": "interlude",
    "アウトロ": "outro", "その他": "other",
}

# 曲リストの「ルート曲」「中間曲」は検索URLがないので、アーティストをここで補う（data/settings.json の
# "extra_artists": {"曲名": "アーティスト"} でも足せる）
EXTRA_ARTISTS = {}

_TIME = re.compile(r"(\d{1,2}):(\d{2})")


def parse_time(s):
    """'1:28' → 88.0。数値ならそのまま。解釈できなければ None"""
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    m = _TIME.fullmatch(s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    try:
        return float(s)
    except ValueError:
        return None


def times_in(text):
    """メモ中の m:ss を順に秒で返す（'1:51のサビ終わり→1:15のサビ始まり' → [111, 75]）"""
    return [int(a) * 60 + int(b) for a, b in _TIME.findall(text or "")]


# ---------- 取得 ----------
def tabs_to_fetch(sheet_id=None, structure_sheet_id=None, conf=None):
    """[(名前, シートID, gid)]。設定されていないシート・タブは入れない"""
    from . import settings
    c = conf or settings.load()
    sid = settings.sheet_id_from(sheet_id) if sheet_id else c["sheet_id"]
    ssid = settings.sheet_id_from(structure_sheet_id) if structure_sheet_id else c["structure_sheet_id"]
    tabs = []
    if sid:
        tabs += [("songs", sid, c["songs_gid"]), ("videos", sid, c["videos_gid"])]
    if ssid:
        tabs += [("structure", ssid, c["structure_gid"]), ("team_songs", ssid, c["team_songs_gid"])]
    return [(n, s, g) for n, s, g in tabs if g is not None]


def fetch_csv(sheet_id=None, out_dir=SHEET_DIR, structure_sheet_id=None):
    out_dir = Path(out_dir)
    tabs = tabs_to_fetch(sheet_id, structure_sheet_id)
    if not tabs:
        raise RuntimeError("スプレッドシートが設定されていません（「☰ → 設定」でシートの URL を入れると使えます）")
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, sid, gid in tabs:
        url = f"https://docs.google.com/spreadsheets/d/{sid}/export?format=csv&gid={gid}"
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = r.read()
        except Exception:
            if name in OPTIONAL_TABS:
                continue
            raise
        if data.lstrip().startswith(b"<"):
            raise RuntimeError("CSVではなくHTMLが返りました。シートを「リンクを知っている全員が閲覧可」にするか、"
                               f"手動で CSV を {out_dir}/{name}.csv に保存してください。")
        p = out_dir / f"{name}.csv"
        p.write_bytes(data)
        paths[name] = p
    return paths


def _rows(path):
    """CSV の行。ファイルが無ければ空（そのシートを使っていない）"""
    p = Path(path)
    if not p.exists():
        return []
    return list(csv.reader(io.StringIO(p.read_text(encoding="utf-8-sig"))))


# ---------- 構成入力 ----------
def parse_structure(path):
    """戻り値: {曲名: {"sections": [{label, role, start, end, memo}], "end": 秒}}"""
    rows = _rows(path)
    head = [h.strip() for h in rows[0]] if rows else []

    def col(prefix, default):
        return next((i for i, h in enumerate(head) if h.startswith(prefix)), default)
    # 見出しで列を探す（「構成」タブは チェック列があってメモが7列目。以前の「構成入力」タブは6列目）
    ci = [col("曲名", 0), col("ラベル", 1), col("開始(m:ss)", 2), col("開始(秒)", 3), col("メモ", 5)]
    songs, drafts, prev = {}, set(), ""
    for r in rows[1:]:
        r = r + [""] * (max(ci) + 1 - len(r))
        name, label, mmss, sec, memo = (r[i].strip() for i in ci)
        if not name and label:       # 曲名が空欄の行は、上の行と同じ曲（「構成」タブは曲の最初の行だけ曲名を入れる）
            name = prev
        prev = name or prev
        if not name or not label:
            continue
        t = parse_time(sec) if sec else parse_time(mmss)
        if t is None:
            t = parse_time(mmss)
        if t is None:
            continue
        song = songs.setdefault(name, {"sections": [], "end": None})
        if memo.startswith("下書き"):
            drafts.add(name)
        if label == "終了":
            song["end"] = float(t)
            continue
        song["sections"].append({"label": label, "role": ROLE.get(label, "other"),
                                 "start": float(t), "memo": memo})
    for name, s in list(songs.items()):
        if any(x["memo"].startswith("下書き") for x in s["sections"]) or name in drafts:
            songs.pop(name)  # 自動解析の下書き（まだ人が確かめていない）は正解として使わない
            continue
        secs = sorted(s["sections"], key=lambda x: x["start"])
        for a, b in zip(secs, secs[1:]):
            a["end"] = b["start"]
        if secs:
            secs[-1]["end"] = s["end"] if s["end"] else None
        s["sections"] = secs
        if not secs or s["end"] is None:
            songs.pop(name)  # 未完成の曲は除外
    return songs


# ---------- 曲リスト ----------
def _query_from_url(url):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("search_query", [""])[0]
    return q.strip()


def parse_song_list(path):
    """戻り値: dict(songs={曲名: 検索クエリ}, routes=[{root, middle, leaf, link_mid_leaf, link_root_mid, ...}])"""
    rows = _rows(path)
    if not rows:
        return {"songs": {}, "routes": []}
    head, body = rows[0], rows[1:]
    songs, routes = {}, []
    from . import settings
    extra = {**EXTRA_ARTISTS, **settings.get("extra_artists")}
    for r in body:
        r = (r + [""] * 7)[:7]
        root, root_info, mid, mid_info, leaf, memo, url = (c.strip() for c in r)
        if not leaf:
            continue
        songs[leaf] = _query_from_url(url) or leaf
        for name in (root, mid):
            if name and name not in songs:
                songs[name] = f"{name} {extra.get(name, '')}".strip()
        route = {"root": root, "middle": mid, "leaf": leaf, "memo": memo, "middle_info": mid_info,
                 "root_bpm_key": root_info}
        t = times_in(memo)
        route["link_mid_leaf"] = {"out": t[0], "in": t[1]} if len(t) >= 2 else None
        # 中間情報は通常「BPM,Key」。時刻が2つあれば ルート→中間 のつなぎとみなす（要確認）
        t2 = times_in(mid_info)
        route["link_root_mid"] = {"out": t2[0], "in": t2[1], "unverified": True} if len(t2) >= 2 else None
        routes.append(route)
    return {"songs": songs, "routes": routes}


# ---------- 動画URL ----------
def parse_videos(path):
    """「動画URL」タブ: 曲名 → YouTube 動画ID。構成入力の秒数を計った動画を入れておけば、推測せずにそれを使う"""
    from .fetch_songs import video_id_from
    out = {}
    if not Path(path).exists():
        return out
    for r in _rows(path)[1:]:
        r = (r + ["", ""])[:2]
        name, url = r[0].strip(), r[1].strip()
        if name and url:
            try:
                out[name] = video_id_from(url)
            except ValueError:
                pass
    return out


def load(sheet_dir=SHEET_DIR, report_change=False):
    """data/sheet/ の CSV を読み、structure.json / songs.json を作って返す。
    中身が同じなら書き直さない（書き直すと曲のキャッシュが作り直されるため）。report_change=True なら (構成, 曲リスト, 変わったか)"""
    sheet_dir = Path(sheet_dir)
    sheet_dir.mkdir(parents=True, exist_ok=True)
    structure = parse_structure(sheet_dir / "structure.csv")
    lst = parse_song_list(sheet_dir / "songs.csv")
    lst["videos"] = parse_videos(sheet_dir / "videos.csv")
    changed = False
    for name, obj in (("structure.json", structure), ("songs.json", lst)):
        p, text = sheet_dir / name, json.dumps(obj, ensure_ascii=False, indent=1)
        if not p.exists() or p.read_text(encoding="utf-8") != text:
            p.write_text(text, encoding="utf-8")
            changed = True
    team = sheet_dir / "team_songs.csv"
    if team.exists():   # 曲リストが変わったら（曲の追加・URL の変更）も「変わった」
        stamp = sheet_dir / ".team_songs.prev"
        cur = team.read_text(encoding="utf-8")
        if not stamp.exists() or stamp.read_text(encoding="utf-8") != cur:
            stamp.write_text(cur, encoding="utf-8")
            changed = True
    if sheet_dir == Path(SHEET_DIR):        # 本物のシートのときだけ（テストの一時フォルダには混ぜない）
        structure = with_checks(structure)
    return (structure, lst, changed) if report_change else (structure, lst)


def with_checks(structure):
    """画面で人が聞いて確かめた構成（backend/checks.py）を足す。同じ曲ならシートより優先"""
    try:
        from .checks import all_checks
        return {**structure, **all_checks()}
    except Exception:          # DB が無い（テストや初回）など
        return structure


def load_cached(sheet_dir=SHEET_DIR):
    sheet_dir = Path(sheet_dir)
    s, l = sheet_dir / "structure.json", sheet_dir / "songs.json"
    if not (s.exists() and l.exists()):
        return load(sheet_dir)
    structure = json.loads(s.read_text(encoding="utf-8"))
    if sheet_dir == Path(SHEET_DIR):
        structure = with_checks(structure)
    return structure, json.loads(l.read_text(encoding="utf-8"))
