"""Spotify / Apple Music のリンクから曲を足す仕組み（backend/musiclink.py と addsong の連携）。ネットには繋がない"""
import json

import pytest

from backend import addsong, db, fetch_songs, musiclink

SPOTIFY_PAGE = '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {"state": {"data": {"entity": {
    "name": "偶像", "artists": [{"name": "YORUNO"}], "duration": 211733,
    "visualIdentity": {"image": [{"url": "https://img/64", "maxWidth": 64}, {"url": "https://img/640", "maxWidth": 640}]}}}}}}}) + "</script></html>"
ITUNES = json.dumps({"resultCount": 2, "results": [
    {"wrapperType": "collection"},
    {"wrapperType": "track", "trackName": "偶像", "artistName": "YORUNO", "trackTimeMillis": 213234,
     "artworkUrl100": "https://is1/x.jpg/100x100bb.jpg", "trackViewUrl": "https://music.apple.com/jp/album/x/1?i=2"}]})

# YouTube Music の曲検索（一覧には長さが無い）と、詳しく調べた結果
MUSIC_LIST = [{"id": "KARAOKE0000", "title": "偶像（カラオケ）"}, {"id": "WRONGLEN000", "title": "偶像"},
              {"id": "SONG0000000", "title": "偶像"}]
FULL = {"WRONGLEN000": {"id": "WRONGLEN000", "title": "偶像", "channel": "別の人", "duration": 150},
        "SONG0000000": {"id": "SONG0000000", "title": "偶像", "channel": "YORUNO", "duration": 213}}
SEARCH = [{"id": "LYRICS00000", "title": "YORUNO - Idol Lyrics", "channel": "fan", "duration": 214}]


@pytest.fixture
def net(monkeypatch, link_on):
    calls = {"get": [], "video": []}

    def fake_get(url, timeout=10):
        calls["get"].append(url)
        return SPOTIFY_PAGE if "spotify" in url else ITUNES

    def fake_video(vid):
        calls["video"].append(vid)
        return FULL[vid]

    monkeypatch.setattr(musiclink, "_get", fake_get)
    monkeypatch.setattr(musiclink, "_ytmusic_songs", lambda q: MUSIC_LIST)
    monkeypatch.setattr(musiclink, "_video", fake_video)
    monkeypatch.setattr(musiclink, "_ytsearch", lambda q, n=12: SEARCH)
    addsong._resolved.clear()
    return calls


@pytest.mark.parametrize("url, want", [
    ("https://open.spotify.com/track/0TestTrack0000000000001?si=abc", ("spotify", "0TestTrack0000000000001", None)),
    ("https://open.spotify.com/intl-ja/track/0TestTrack0000000000001", ("spotify", "0TestTrack0000000000001", None)),
    ("spotify:track:0TestTrack0000000000001", ("spotify", "0TestTrack0000000000001", None)),
    ("https://music.apple.com/jp/album/%E3%82%A2/1000000001?i=1000000002", ("apple", "1000000002", "jp")),
    ("https://music.apple.com/us/song/idol/1000000002", ("apple", "1000000002", "us")),
])
def test_parse(url, want):
    assert musiclink.parse(url) == want


@pytest.mark.parametrize("url", ["https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
                                 "https://music.apple.com/jp/album/x/1000000001"])
def test_albums_and_playlists_are_explained(url):
    with pytest.raises(ValueError, match="1曲"):
        musiclink.parse(url)


def test_service_of():
    assert musiclink.service_of("https://youtu.be/TESTVIDEO01") is None
    assert musiclink.service_of("https://open.spotify.com/track/abc") == "spotify"
    assert musiclink.service_of("https://music.apple.com/jp/song/x/1") == "apple"


def test_track_info(net):
    s = musiclink.track_info("https://open.spotify.com/track/abc")
    assert (s["title"], s["artist"], s["duration"], s["artwork"]) == ("偶像", "YORUNO", 211.7, "https://img/640")
    a = musiclink.track_info("https://music.apple.com/jp/song/idol/1000000002")
    assert (a["title"], a["duration"], a["artwork"]) == ("偶像", 213.2, "https://is1/x.jpg/600x600bb.jpg")
    assert "id=1000000002&country=jp" in net["get"][-1]


def test_find_video_prefers_album_audio_with_same_length(net):
    v = musiclink.resolve("https://open.spotify.com/track/abc")["video"]
    assert v["id"] == "SONG0000000"
    assert "KARAOKE0000" not in net["video"]          # カラオケは詳しく調べもしない


def test_find_video_falls_back_and_explains(net, monkeypatch):
    monkeypatch.setattr(musiclink, "_ytmusic_songs", lambda q: [])
    monkeypatch.setattr(musiclink, "_ytsearch", lambda q, n=12: [dict(SEARCH[0], duration=300)])
    with pytest.raises(RuntimeError, match="見つかりません"):
        musiclink.resolve("https://open.spotify.com/track/abc")


def test_clean_title():
    assert musiclink._clean_title("Song - Remastered 2011") == "Song"
    assert musiclink._clean_title("Song (feat. X)") == "Song"


@pytest.fixture
def env(tmp_path, monkeypatch, net):
    audio, ana, sheet, jackets = (tmp_path / n for n in ("audio", "analysis", "sheet", "jackets"))
    for d in (audio, ana, sheet):
        d.mkdir()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(addsong, "AUDIO_DIR", audio)
    monkeypatch.setattr(addsong, "ANALYSIS_DIR", ana)
    monkeypatch.setattr(addsong, "JACKET_DIR", jackets)
    monkeypatch.setattr(fetch_songs, "SHEET_DIR", sheet)

    def fake_download(vid, hook):
        (audio / f"{vid}.mp3").write_bytes(b"x")
        return {"id": vid, "title": "偶像", "duration": 213}

    def fake_analyze(tid, con):
        return {"tempo": {"bpm": 166}, "key": {"name": "A# minor"}}

    monkeypatch.setattr(addsong, "_download", fake_download)
    monkeypatch.setattr(addsong, "_analyze", fake_analyze)
    monkeypatch.setattr(addsong, "_fetch_image", lambda url: b"jpg:" + url.encode())
    return {"jackets": jackets}


def test_lookup_uses_service_names(env):
    info = addsong.lookup("https://music.apple.com/jp/song/idol/1000000002")
    assert (info["video_id"], info["title"], info["artist"]) == ("SONG0000000", "偶像", "YORUNO")
    assert info["source"]["name"] == "Apple Music" and info["existing"] is None


def test_add_from_spotify_downloads_youtube_audio_and_saves_jacket(env, net):
    url = "https://open.spotify.com/track/abc"
    addsong.lookup(url)
    n_get = len(net["get"])
    j = addsong.submit(url, "偶像", "YORUNO", run_now=True)
    assert j["stage"] == "done", j
    assert len(net["get"]) == n_get                    # 調べた結果を使い回す
    t = db.connect().execute("SELECT * FROM tracks WHERE id=?", (j["track_id"],)).fetchone()
    assert t["source_id"] == "yt:SONG0000000" and t["artist"] == "YORUNO"
    assert (env["jackets"] / "偶像.jpg").read_bytes() == b"jpg:https://img/640"


def test_existing_jacket_is_kept(env):
    env["jackets"].mkdir()
    (env["jackets"] / "偶像.png").write_bytes(b"mine")
    addsong.submit("https://open.spotify.com/track/abc", "偶像", run_now=True)
    assert not (env["jackets"] / "偶像.jpg").exists()


def test_submit_rejects_playlist_link(env):
    with pytest.raises(ValueError, match="1曲"):
        addsong.submit("https://open.spotify.com/playlist/xyz", "偶像")
