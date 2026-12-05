"""Spotify / Apple Music の曲のリンク → 曲名・アーティスト・長さ・ジャケット → YouTube の同じ音源。

Spotify と Apple Music の音は DRM で守られていて取れない（公式 API でも 30 秒の試聴まで）。
そこでリンクからは「どの曲か」だけを読み、音は今までどおり YouTube から取る。
長さが分かるので、fetch_songs.choose() で「長さが ±4秒 で同じ・Topic（アルバム音源）優先・カバー/ライブ除外」
の動画を選べる。

アルバム・プレイリストのリンクは、中の曲の一覧（collection）にして、1曲ずつ上と同じように探す。

どちらもログインや API キーは要らない
  Spotify       埋め込みページ（open.spotify.com/embed/<track|album|playlist>/<id>）に入っている情報
                （プレイリストは埋め込みページに出る分まで。長いものは最初の 100 曲ほど）
  Apple Music   曲・アルバム: iTunes Lookup API（itunes.apple.com/lookup?id=<id>&country=<国>）
                プレイリスト: ページ（music.apple.com/<国>/playlist/…）に埋め込まれた一覧
"""
import json
import re
import urllib.parse
import urllib.request

from .fetch_songs import BAD_WORDS, choose

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
SERVICE_JA = {"spotify": "Spotify", "apple": "Apple Music"}

_SPOTIFY = re.compile(r"open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?(track|album|playlist|artist|episode)/([A-Za-z0-9]+)", re.I)
_SPOTIFY_URI = re.compile(r"^spotify:(track|album|playlist|artist|episode):([A-Za-z0-9]+)$")
_APPLE = re.compile(r"music\.apple\.com/([a-z]{2})/(album|song|playlist|artist|music-video)/(?:[^/?#]+/)?([A-Za-z0-9.-]+)", re.I)


def service_of(url):
    """'spotify' / 'apple' / None（YouTube など）"""
    u = (url or "").strip()
    if _SPOTIFY.search(u) or _SPOTIFY_URI.match(u):
        return "spotify"
    if _APPLE.search(u):
        return "apple"
    return None


def parse_any(url):
    """リンク → (サービス, 種類 track/album/playlist, id, 国)。アーティストなどは理由付きで ValueError"""
    u = (url or "").strip()
    m = _SPOTIFY.search(u) or _SPOTIFY_URI.match(u)
    if m:
        kind, tid = m.group(1).lower(), m.group(2)
        if kind not in ("track", "album", "playlist"):
            raise ValueError("Spotify は曲・アルバム・プレイリストのリンクが使えます（アーティストやポッドキャストは使えません）")
        return "spotify", kind, tid, None
    m = _APPLE.search(u)
    if m:
        country, kind, last = m.group(1).lower(), m.group(2).lower(), m.group(3)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
        if kind == "album" and q.get("i"):           # アルバムの中の1曲: /album/名前/123?i=456
            return "apple", "track", q["i"][0], country
        if kind == "song" and last.isdigit():
            return "apple", "track", last, country
        if kind == "album" and last.isdigit():
            return "apple", "album", last, country
        if kind == "playlist" and last.startswith("pl."):
            return "apple", "playlist", last, country
        raise ValueError("Apple Music は曲・アルバム・プレイリストのリンクが使えます（アーティストやミュージックビデオは使えません）")
    raise ValueError("Spotify か Apple Music のリンクとして読めません")


def parse(url):
    """曲のリンク → (サービス, 曲のid, 国)。アルバム・プレイリストは ValueError（collection を使う）"""
    service, kind, tid, country = parse_any(url)
    if kind != "track":
        raise ValueError("アルバム・プレイリストのリンクです（曲の一覧から選んでください）")
    return service, tid, country


def is_collection(url):
    try:
        return parse_any(url)[1] != "track"
    except ValueError:
        return False


# ---------- ネット（テストでは差し替える） ----------
def _get(url, timeout=10):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _ydl(flat):
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    if flat:
        opts.update(extract_flat="in_playlist", playlistend=12)
    return yt_dlp.YoutubeDL(opts)  # type: ignore[arg-type]


def _ytsearch(query, n=12):
    """YouTube の普通の検索（一覧の段階で長さ・チャンネルが分かる）"""
    with _ydl(True) as y:
        return list((y.extract_info(f"ytsearch{n}:{query}", download=False) or {}).get("entries") or [])


def _ytmusic_songs(query):
    """YouTube Music の「曲」検索。アルバム音源そのもの（MV ではない）が上に来る。一覧には長さが無い"""
    url = "https://music.youtube.com/search?q=" + urllib.parse.quote(query) + "#songs"
    with _ydl(True) as y:
        return list((y.extract_info(url, download=False) or {}).get("entries") or [])


def _video(vid):
    with _ydl(False) as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False) or {}


# ---------- 曲の情報 ----------
def _spotify(tid):
    h = _get(f"https://open.spotify.com/embed/track/{tid}")
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', h, re.S)
    if not m:
        raise RuntimeError("Spotify のページから曲の情報を読めませんでした")
    e = (((json.loads(m.group(1)).get("props") or {}).get("pageProps") or {}).get("state") or {}).get("data", {}).get("entity") or {}
    if not e.get("name"):
        raise RuntimeError("Spotify の曲が見つかりません（リンクを確認してください）")
    imgs = sorted((e.get("visualIdentity") or {}).get("image") or [], key=lambda i: i.get("maxWidth") or 0)
    return {"service": "spotify", "id": tid, "title": e["name"],
            "artist": ", ".join(a["name"] for a in e.get("artists") or [] if a.get("name")),
            "duration": round(e["duration"] / 1000, 1) if e.get("duration") else None,
            "artwork": imgs[-1]["url"] if imgs else None,
            "url": f"https://open.spotify.com/track/{tid}"}


def _apple(tid, country):
    j = json.loads(_get(f"https://itunes.apple.com/lookup?id={tid}&country={country or 'jp'}&entity=song"))
    r = next((x for x in j.get("results") or [] if x.get("wrapperType") == "track"), None)
    if not r:
        raise RuntimeError("Apple Music の曲が見つかりません（リンクを確認してください）")
    art = r.get("artworkUrl100") or ""
    return {"service": "apple", "id": tid, "title": r.get("trackName") or "", "artist": r.get("artistName") or "",
            "duration": round(r["trackTimeMillis"] / 1000, 1) if r.get("trackTimeMillis") else None,
            "artwork": re.sub(r"/\d+x\d+bb\.", "/600x600bb.", art) or None,
            "url": r.get("trackViewUrl") or "", "genre": r.get("primaryGenreName") or ""}


def track_info(url):
    service, tid, country = parse(url)
    try:
        return _spotify(tid) if service == "spotify" else _apple(tid, country)
    except (OSError, ValueError) as e:            # ネットにつながらない・ページの形が変わった
        raise RuntimeError(f"{SERVICE_JA[service]} から曲の情報を取れませんでした: {e}") from e


# ---------- アルバム・プレイリスト ----------
def _next_data(html):
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Spotify のページから一覧を読めませんでした")
    return (((json.loads(m.group(1)).get("props") or {}).get("pageProps") or {}).get("state") or {}).get("data", {}).get("entity") or {}


def _spotify_collection(kind, cid):
    e = _next_data(_get(f"https://open.spotify.com/embed/{kind}/{cid}"))
    tracks = []
    for t in e.get("trackList") or []:
        m = re.match(r"spotify:track:([A-Za-z0-9]+)$", t.get("uri") or "")
        if not m or not t.get("title"):
            continue
        tracks.append({"title": t["title"], "artist": re.sub(r"\s+", " ", (t.get("subtitle") or "").replace("\xa0", " ")).strip(),
                       "duration": round(t["duration"] / 1000, 1) if t.get("duration") else None,
                       "url": f"https://open.spotify.com/track/{m.group(1)}"})
    imgs = sorted((e.get("visualIdentity") or {}).get("image") or e.get("coverArt", {}).get("sources") or [],
                  key=lambda i: i.get("maxWidth") or i.get("width") or 0)
    return {"name": e.get("name") or e.get("title") or "", "artwork": imgs[-1]["url"] if imgs else None, "tracks": tracks}


def _apple_album(cid, country):
    j = json.loads(_get(f"https://itunes.apple.com/lookup?id={cid}&country={country or 'jp'}&entity=song&limit=200"))
    res = j.get("results") or []
    album = next((r for r in res if r.get("wrapperType") == "collection"), {})
    tracks = [{"title": r.get("trackName") or "", "artist": r.get("artistName") or "",
               "duration": round(r["trackTimeMillis"] / 1000, 1) if r.get("trackTimeMillis") else None,
               "url": f"https://music.apple.com/{country or 'jp'}/song/{r['trackId']}"}
              for r in res if r.get("wrapperType") == "track" and r.get("trackId")]
    art = album.get("artworkUrl100") or ""
    return {"name": album.get("collectionName") or "", "artwork": re.sub(r"/\d+x\d+bb\.", "/600x600bb.", art) or None,
            "tracks": tracks}


def _apple_playlist(cid, country):
    h = _get(f"https://music.apple.com/{country or 'jp'}/playlist/x/{cid}")
    m = re.search(r'<script type="application/json" id="serialized-server-data">(.*?)</script>', h, re.S)
    if not m:
        raise RuntimeError("Apple Music のページから一覧を読めませんでした")
    found, name = [], ""

    def walk(o):
        nonlocal name
        if isinstance(o, dict):
            cd = o.get("contentDescriptor")
            if isinstance(cd, dict) and cd.get("kind") == "song" and o.get("title"):
                found.append(o)
                return
            if not name and o.get("title") and isinstance(cd, dict) and cd.get("kind") == "playlist":
                name = o["title"]
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(json.loads(m.group(1)))
    tracks, seen = [], set()
    for o in found:
        url = o["contentDescriptor"].get("url") or ""
        if not url or url in seen:
            continue
        seen.add(url)
        tracks.append({"title": o["title"], "artist": o.get("artistName") or "",
                       "duration": round(o["duration"] / 1000, 1) if o.get("duration") else None, "url": url})
    t = re.search(r"<title>(.*?)</title>", h, re.S)
    return {"name": name or (re.sub(r"\s*-\s*Apple Music.*$", "", t.group(1)).strip() if t else ""),
            "artwork": None, "tracks": tracks}


def collection(url):
    """アルバム・プレイリストのリンク → {"service", "kind", "name", "artwork", "tracks": [{title, artist, duration, url}]}"""
    service, kind, cid, country = parse_any(url)
    if kind == "track":
        raise ValueError("曲のリンクです")
    try:
        if service == "spotify":
            c = _spotify_collection(kind, cid)
        elif kind == "album":
            c = _apple_album(cid, country)
        else:
            c = _apple_playlist(cid, country)
    except (OSError, ValueError) as e:
        raise RuntimeError(f"{SERVICE_JA[service]} から一覧を取れませんでした: {e}") from e
    if not c["tracks"]:
        raise RuntimeError(f"{SERVICE_JA[service]} の{'アルバム' if kind == 'album' else 'プレイリスト'}に曲が見つかりません"
                           "（非公開のプレイリストは読めません）")
    return {"service": service, "kind": kind, **c}


# ---------- YouTube の同じ音源 ----------
def _clean_title(t):
    """'偶像 - Remastered 2023' / 'Song (feat. X)' の付け足しを検索から外す"""
    t = re.sub(r"\s+-\s+.*(remaster|version|mix|edit|ver\.).*$", "", t, flags=re.I)
    return re.sub(r"\s*[(（\[]\s*(feat|ft|with)\.?[^)）\]]*[)）\]]", "", t, flags=re.I).strip() or t


def find_video(song, n_music=4):
    """曲の情報 → YouTube の動画（choose の結果）。見つからなければ None
    1. YouTube Music の曲検索の上位（カバー・カラオケ等を除く）を詳しく調べ、長さ ±4秒で曲名かアーティストが合うもの
    2. なければ普通の検索（公式 MV など。MV はドラマ部分で長さがずれるので、長さが合うものだけ）"""
    title, artist = _clean_title(song["title"]), (song["artist"] or "").split(",")[0].strip()
    q = f"{artist} {title}".strip()
    dur = song.get("duration")
    full = []
    for e in _ytmusic_songs(q):
        if len(full) >= n_music:
            break
        if not e or not e.get("id") or BAD_WORDS.search(e.get("title") or ""):
            continue
        try:
            info = _video(e["id"])
        except Exception:
            continue
        info.setdefault("id", e["id"])
        full.append(info)
    pick = choose(full, dur, artist, title)
    if pick:
        return pick
    return choose(_ytsearch(q), dur, artist, title)


def resolve(url):
    """リンク → {"song": 曲の情報, "video": YouTube の動画}。動画が見つからなければ RuntimeError"""
    song = track_info(url)
    try:
        video = find_video(song)
    except Exception as e:
        raise RuntimeError(f"YouTube の検索に失敗しました: {e}") from e
    if not video:
        d = f"（長さ {song['duration']:.0f}秒 ±4秒）" if song.get("duration") else ""
        raise RuntimeError(f"「{song['artist']} - {song['title']}」の同じ音源{d}が YouTube で見つかりません。"
                           "YouTube の URL を直接貼ってください")
    return {"song": song, "video": video}
