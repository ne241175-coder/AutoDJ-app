"""ジャンルのおすすめ: 曲の情報 → 同じアーティスト → よく使う × 音の似ている曲。追加するときのジャンル"""
import numpy as np
import pytest

from backend import addsong, bridges, db, genreguess as gg


def test_from_tag_uses_library_spelling():
    known = ["J-pop", "HipHop", "アイドル"]
    assert gg.from_tag("J-Pop", known) == ["J-pop"]
    assert gg.from_tag("Hip-Hop/Rap", known) == ["HipHop"]
    assert gg.from_tag("Electronic; Dance", known) == ["Electro", "EDM"]
    assert gg.from_tag("Shoegaze", known) == ["Shoegaze"]           # 知らないジャンルはそのまま
    assert gg.from_tag("(13)", known) == [] or gg.from_tag("13", known) == []


def _ana(seed, bpm=120, mode="major"):
    """音の指紋の材料（似せたい曲は同じ seed）"""
    r = np.random.default_rng(seed)
    n = 16
    base = r.normal(size=13)
    return {"tempo": {"bpm": bpm, "groove": {"low": list(r.random(16)), "full": list(r.random(16))}},
            "key": {"mode": mode, "camelot": "8B"},
            "structure": {"bar_data": {
                "mfcc": (base + 0.05 * np.random.default_rng(seed + 100).normal(size=(n, 13))).tolist(),
                "rms": list(-20 + r.normal(size=n)), "low": list(-30 + r.normal(size=n)), "perc": list(r.random(n)),
                "vocal4": r.random((n, 4, 3)).tolist(), "treble4": r.random((n, 4, 3)).tolist(), "sbass4": r.random((n, 4, 3)).tolist()}}}


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(bridges, "SHEET_DIR", tmp_path / "sheet")
    gg._cache.update(key=None, fps={})
    con = db.connect()
    # id: (曲名, アーティスト, ジャンル, 音の種)  Rock の曲どうし・Jazz の曲どうしは音が似ている
    songs = {1: ("曲A", "歌手X", "Rock", 1), 2: ("曲B", "歌手Y", "Rock", 1), 3: ("曲C", "歌手Z", "Rock", 1),
             4: ("曲D", "歌手W", "Jazz", 2), 5: ("曲E", "歌手V", "Jazz", 2),
             6: ("曲F", "歌手X", "", 2),          # 音は Jazz、アーティストは Rock の曲と同じ
             7: ("曲G", "歌手Q", "", 2)}          # 音は Jazz、アーティストの手がかりなし
    for i, (t, a, g, _) in songs.items():
        con.execute("INSERT INTO tracks(id, title, artist, file_path, genre, added_at, analyzed_at) VALUES(?,?,?,?,?,?,?)",
                    (i, t, a, "/x", g, db.now(), db.now()))
    con.commit()
    ana = {i: _ana(seed) for i, (*_, seed) in songs.items()}
    monkeypatch.setattr(gg, "load_analysis", lambda i: ana.get(i))
    monkeypatch.setattr(gg, "MIN_LABELED", 3)
    return con


def test_sound_finds_similar_songs(lib):
    r = gg.from_sound(7, lib)
    assert r[0]["genre"] == "Jazz" and set(r[0]["examples"]) == {"曲D", "曲E"}


def test_rank_order_tag_artist_then_common_and_sound(lib):
    items = gg.rank(6, lib, {i: v["genres"] for i, v in bridges.track_genres(lib).items() if v["genres"]}, tag="Funk")
    assert [(x["genre"], x["from"]) for x in items[:2]] == [("Funk", "tag"), ("Rock", "artist")]
    assert ("Jazz", "sound") in [(x["genre"], x["from"]) for x in items]
    # アーティストの手がかりが無ければ、音の似ている Jazz が Rock（曲が多い）より先
    g7 = [x["genre"] for x in gg.suggest(7, lib)["items"]]
    assert g7.index("Jazz") < g7.index("Rock")


def test_suggest_before_adding_uses_artist(lib):
    s = gg.suggest(tag=None, artist="歌手x", con=lib)       # 大文字小文字は区別しない
    assert s["items"][0] == {"genre": "Rock", "from": "artist", "why": "同じアーティストの曲（1曲）", "examples": []}
    assert set(s["known"]) == {"Rock", "Jazz"}


def test_evaluate_is_stable(lib):
    r = gg.evaluate(lib)
    assert r == gg.evaluate(lib) and r["n"] == 2                 # いちばん多い Rock 以外（Jazz の2曲）で測る
    assert r["top3"] == 2 and r["mrr"] >= r["baseline_mrr"]      # 音の似ている Jazz を当てる


@pytest.fixture
def env(tmp_path, monkeypatch):
    audio, ana = tmp_path / "audio", tmp_path / "analysis"
    audio.mkdir()
    ana.mkdir()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(bridges, "SHEET_DIR", tmp_path / "sheet")
    monkeypatch.setattr(addsong, "AUDIO_DIR", audio)
    monkeypatch.setattr(addsong, "ANALYSIS_DIR", ana)
    monkeypatch.setattr(addsong, "JACKET_DIR", tmp_path / "jackets")
    monkeypatch.setattr(addsong, "_analyze", lambda tid, con: {"tempo": {"bpm": 120}, "key": {"name": "C major"}})
    monkeypatch.setattr(addsong, "_ffprobe", lambda p: {"genre": "J-Pop"})
    return tmp_path


def test_added_song_gets_chosen_genres_not_jpop(env):
    src = env / "Artist X - 曲Y.mp3"
    src.write_bytes(b"ID3 fake")
    j = addsong.submit_file(src, "曲Y", "Artist X", run_now=True, genres="Rock, アニメ")
    assert j["stage"] == "done" and j["genres"] == ["Rock", "アニメ"]
    tg = bridges.track_genres()[j["track_id"]]
    assert tg == {"genres": {"Rock", "アニメ"}, "from": "screen"}


def test_added_song_without_genre_gets_suggestion(env):
    src = env / "曲Z.mp3"
    src.write_bytes(b"ID3 fake 2")
    j = addsong.submit_file(src, "曲Z", run_now=True)
    con = db.connect()
    assert con.execute("SELECT genre FROM tracks WHERE id=?", (j["track_id"],)).fetchone()[0] == ""   # 勝手に J-pop にしない
    assert j["genre_suggest"][0]["genre"] == "J-pop" and j["genre_suggest"][0]["from"] == "tag"         # ファイルの情報から
    assert "ジャンルはまだ" in j["message"]


def test_api_genre_suggest(env):
    from backend.app import app
    c = app.test_client()
    r = c.get("/api/genre_suggest?tag=Hip-Hop%2FRap").get_json()
    assert r["items"][0]["genre"] == "HipHop"
    assert c.get("/api/tracks/999/genre_suggest").status_code in (200, 400)
