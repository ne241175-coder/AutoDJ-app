"""ジャンル横断（仕様書 7A 章）: ジャンルの付け方・橋の登録・評価からの学習・セットの組み立て"""
import pytest

from backend import bridges as br
from backend import db

FOUR = {"low": [1, 0, 0, 0] * 4, "full": [1, 0, .5, 0] * 4}
EIGHT = {"low": [1, 0, 0, 0, 0, 0, 0, 0, .9, 0, .4, 0, 0, 0, 0, 0], "full": [1, 0, .5, 0] * 4}

# id: (曲名, ジャンル, BPM, Camelot, ノリ)
SONGS = {
    1: ("曲P1", "J-pop", 128, "8A", FOUR),
    2: ("曲P2", "J-pop", 126, "8A", FOUR),
    3: ("曲P3", "J-pop", 100, "3B", EIGHT),
    4: ("曲P4", "J-pop", 130, "9A", FOUR),
    5: ("曲R1", "Rock", 128, "8A", FOUR),      # 曲P1 と全部そろう → 候補の1位
    6: ("曲R2", "Rock", 150, "2B", EIGHT),
    7: ("曲R3", "Rock", 140, "7A", EIGHT),
    8: ("曲F1", "Funk", 110, "5A", EIGHT),
    9: ("曲F2", "Funk", 112, "5A", EIGHT),
}


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(br, "SHEET_DIR", tmp_path / "sheet")          # チームのシートは無し
    con = db.connect()
    for i, (t, g, *_rest) in SONGS.items():
        con.execute("INSERT INTO tracks(id, title, file_path, genre, added_at, analyzed_at) VALUES(?,?,?,?,?,?)",
                    (i, t, f"/x/{i}.mp3", g, db.now(), db.now()))
    con.commit()

    def fake(i):
        if i not in SONGS:
            return None
        _, _, bpm, cam, gr = SONGS[i]
        return {"tempo": {"bpm": bpm, "groove": gr}, "key": {"camelot": cam}}
    monkeypatch.setattr(br, "load_analysis", fake)
    return con


def near(a, b):
    """ブロックの中のつながりやすさ（テスト用: BPM が近いほど高い）"""
    return -abs(SONGS[a][2] - SONGS[b][2])


def test_genres_screen_beats_sheet_beats_db(lib, tmp_path):
    (tmp_path / "sheet").mkdir()
    (tmp_path / "sheet" / "team_songs.csv").write_text("曲名,ジャンル1,ジャンル2,ジャンル3\n曲P1,J-pop,アイドル,\n", encoding="utf-8")
    tg = br.track_genres(lib)
    assert tg[1] == {"genres": {"J-pop", "アイドル"}, "from": "sheet"} and tg[5]["from"] == "db"
    assert br.set_genres(1, "Rock、 Funk", lib) == {"genres": {"Rock", "Funk"}, "from": "screen"}
    assert br.set_genres(1, [], lib)["from"] == "sheet"           # 空にすると元に戻る
    with pytest.raises(KeyError):
        br.set_genres(99, "Rock", lib)
    assert dict(br.genre_counts(lib))["J-pop"] == 4


def test_candidates_are_other_genres_best_first(lib):
    r = br.bridges(1, con=lib)
    ids = [x["id"] for x in r["items"]]
    assert ids[0] == 5 and not {2, 3, 4} & set(ids)               # 同じジャンルの曲は出ない
    top = r["items"][0]
    assert set(top["kinds"]) == {"tempo", "key", "groove"} and top["new_genres"] == ["Rock"] and top["registered"] is None
    assert {x["id"] for x in br.bridges(1, con=lib, to_genre="Funk")["items"]} == {8, 9}


def test_registered_bridge_comes_first_and_sets_link_points(lib):
    b = br.register(1, 8, out_sec=95.5, in_sec=12.0, rating=5, memo="サビ終わりでカット", con=lib)
    assert b["features"]["tempo"] < 0.5 and b["rating"] == 5
    first = br.bridges(1, con=lib)["items"][0]
    assert first["id"] == 8 and first["registered"]["rating"] == 5      # 点数は低くても、登録した橋が一番上
    assert br.links_for([3, 1, 8], lib) == {(1, 2): {"out": 95.5, "in": 12.0, "kind": "登録した橋", "why": "ブリッジとして登録"}}
    # 同じ組はあとから上書き
    assert br.register(1, 8, rating=2, con=lib)["rating"] == 2 and len(br.list_bridges(lib)) == 1
    with pytest.raises(ValueError):
        br.register(1, 1, con=lib)
    with pytest.raises(ValueError):
        br.register(1, 5, rating=9, con=lib)
    br.delete(b["id"], lib)
    assert br.list_bridges(lib) == []


def test_model_learns_which_common_point_matters(lib):
    assert br.model(lib)["source"] == "default"
    # ノリが同じ組は高評価、テンポとキーだけ同じでノリが違う組は低評価 → ノリの重みが上がる
    SONGS[10] = ("曲R4", "Rock", 128, "8A", EIGHT)
    lib.execute("INSERT INTO tracks(id, title, file_path, genre, added_at, analyzed_at) VALUES(10,'曲R4','/x','Rock',?,?)",
                (db.now(), db.now()))
    try:
        br.register(1, 5, rating=5, con=lib)       # 全部そろう
        br.register(3, 6, rating=5, con=lib)       # ノリだけ
        br.register(3, 7, rating=5, con=lib)       # ノリだけ
        br.register(1, 10, rating=1, con=lib)      # テンポ・キーだけ
        br.register(2, 10, rating=1, con=lib)
        m = br.model(lib)
    finally:
        del SONGS[10]
    assert m["source"] == "learned" and m["n_rated"] == 5
    assert m["weights"]["groove"] > br.W_GROOVE and sum(m["weights"].values()) == pytest.approx(1, abs=1e-3)


def test_build_set_blocks_and_bridges(lib):
    r = br.build_set([{"genre": "J-pop", "n": 3}, {"genre": "Rock", "n": 2}], con=lib, pair_score=near)
    songs = [s["id"] for s in r["songs"]]
    assert len(songs) == 5 and len(set(songs)) == 5
    assert [s["block"] for s in r["songs"]] == [0, 0, 0, 1, 1]
    assert (songs[2], songs[3]) == (1, 5)                           # 境目は候補の1位の橋
    assert r["songs"][2]["role"] == "bridge_out" and r["songs"][3]["role"] == "bridge_in"
    assert r["bridges"][0]["at"] == 2 and not r["bridges"][0]["registered"] and r["warnings"]


def test_build_set_uses_registered_bridge_and_start(lib):
    br.register(4, 6, rating=4, con=lib)
    br.register(7, 9, rating=5, con=lib)
    r = br.build_set([{"genre": "J-pop", "n": 2}, {"genre": "Rock", "n": 2}, {"genre": "Funk", "n": 2}],
                     start=2, con=lib, pair_score=near)
    assert [s["id"] for s in r["songs"]] == [2, 4, 6, 7, 9, 8]
    assert [b["registered"] for b in r["bridges"]] == [True, True] and not r["warnings"]
    assert r["songs"][0]["role"] == "start"


def test_build_set_errors(lib):
    with pytest.raises(ValueError, match="曲がありません"):
        br.build_set([{"genre": "Jazz", "n": 2}], con=lib, pair_score=near)
    with pytest.raises(ValueError, match="別のジャンル"):
        br.build_set([{"genre": "Rock", "n": 2}, {"genre": "Rock", "n": 2}], con=lib, pair_score=near)
    with pytest.raises(ValueError, match="最初のブロック"):
        br.build_set([{"genre": "J-pop", "n": 2}, {"genre": "Rock", "n": 2}], start=5, con=lib, pair_score=near)
    # 足りなければ、ある分だけにして知らせる
    r = br.build_set([{"genre": "Funk", "n": 5}, {"genre": "Rock", "n": 1}], con=lib, pair_score=near)
    assert len(r["songs"]) == 3 and any("足りない" in w for w in r["warnings"])


def test_api(lib, monkeypatch):
    from backend.app import app
    c = app.test_client()
    r = c.post("/api/bridges", json={"from": 1, "to": 5, "rating": 4, "out": 60, "in": 8})
    assert r.status_code == 200 and r.get_json()["bridge"]["kinds"]
    lst = c.get("/api/bridges/list").get_json()
    assert len(lst["bridges"]) == 1 and {"genre": "J-pop", "n": 4} in lst["genres"]
    assert c.get("/api/bridges?from=1").get_json()["items"][0]["registered"]["rating"] == 4
    assert c.post("/api/tracks/3/genres", json={"genres": ["Funk"]}).get_json()["genres"] == ["Funk"]
    assert c.post("/api/bridges", json={"from": 1, "to": 1}).status_code == 400
    monkeypatch.setattr(br, "_link_scorer", lambda con: near)
    s = c.post("/api/set", json={"blocks": [{"genre": "J-pop", "n": 2}, {"genre": "Rock", "n": 2}]}).get_json()
    assert [x["id"] for x in s["songs"]][1:3] == [1, 5]
    assert c.post("/api/set", json={"blocks": []}).status_code == 400
    assert c.delete(f"/api/bridges/{lst['bridges'][0]['id']}").status_code == 200
    assert c.delete("/api/bridges/999").status_code == 404
