"""画面から曲を足す仕組みの確認（backend/addsong.py・/api/add・/api/routes）。YouTube には繋がない"""
import pytest

from backend import addsong, db, fetch_songs


@pytest.fixture
def env(tmp_path, monkeypatch, link_on):
    audio, ana, sheet = tmp_path / "audio", tmp_path / "analysis", tmp_path / "sheet"
    for d in (audio, ana, sheet):
        d.mkdir()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(addsong, "AUDIO_DIR", audio)
    monkeypatch.setattr(addsong, "ANALYSIS_DIR", ana)
    monkeypatch.setattr(fetch_songs, "SHEET_DIR", sheet)
    calls = {"download": 0, "analyze": []}

    def fake_info(vid):
        return {"id": vid, "title": "YORUNO「偶像」Official Music Video", "channel": "Kaze / YORUNO", "duration": 213}

    def fake_download(vid, hook):
        calls["download"] += 1
        hook({"status": "downloading", "downloaded_bytes": 5, "total_bytes": 10})
        (audio / f"{vid}.mp3").write_bytes(b"x")
        hook({"status": "finished"})
        return {"id": vid, "title": "YORUNO「偶像」Official Music Video", "duration": 213}

    def fake_analyze(tid, con):
        calls["analyze"].append(tid)
        con.execute("UPDATE tracks SET analyzed_at='now', bpm=166 WHERE id=?", (tid,))
        con.commit()
        return {"tempo": {"bpm": 166}, "key": {"name": "A# minor"}}

    monkeypatch.setattr(addsong, "_info", fake_info)
    monkeypatch.setattr(addsong, "_download", fake_download)
    monkeypatch.setattr(addsong, "_analyze", fake_analyze)
    return {"tmp": tmp_path, "audio": audio, "sheet": sheet, "calls": calls}


@pytest.mark.parametrize("info, want", [
    ({"title": "YORUNO「偶像」Official Music Video", "channel": "Kaze / YORUNO"}, "偶像"),
    ({"title": "米田玄人 MV「RUNNER」", "channel": "米田玄人"}, "RUNNER"),
    ({"title": "Mr. BLUE ORANGE - 赤と冬", "channel": "Mr. BLUE ORANGE"}, "赤と冬"),
    ({"title": "Official眼鏡dism - ノーリスク［Official Video］", "channel": "Official眼鏡dism"}, "ノーリスク"),
    ({"title": "夜の歌い手 / トリモーション", "channel": "トリモーション"}, "夜の歌い手"),
    ({"title": "【MV】歌い手 / Faundy", "channel": "Faundy"}, "歌い手"),
    ({"title": "Utaite", "track": "歌い手", "artist": "Faundy", "channel": "Faundy - Topic"}, "歌い手"),
    ({"title": "WHITEBLUE - ‘DASH’ M/V", "channel": "WHITEBLUE"}, "DASH"),
    ({"title": 'THRICE "What is Time?" M/V', "channel": "XYZ Entertainment"}, "What is Time?"),
    ({"title": "SOUL'd IN『ポピカウ』(HD)", "channel": "SOUL'd IN"}, "ポピカウ"),
])
def test_guess_title(info, want):
    assert addsong.guess_title(info)[0] == want


def test_add_song_registers_analyzes_and_adds_route(env):
    j = addsong.submit("https://youtu.be/TESTVIDEO01", "偶像", "YORUNO", ["赤と冬", "RUNNER", "偶像"], run_now=True)
    assert j["stage"] == "done", j
    con = db.connect()
    t = con.execute("SELECT * FROM tracks WHERE id=?", (j["track_id"],)).fetchone()
    assert t["title"] == "偶像" and t["source_id"] == "yt:TESTVIDEO01" and t["artist"] == "YORUNO"
    assert t["analyzed_at"] and con.execute("SELECT name FROM sets WHERE id=?", (t["set_id"],)).fetchone()["name"] == "sheet"
    assert [(r["root"], r["middle"], r["leaf"]) for r in db.list_routes(con)] == [("赤と冬", "RUNNER", "偶像")]
    # downloads.csv に手動指定として残る（あとで sheet-fetch しても選び直さない）
    assert fetch_songs._manual_overrides()["偶像"]["status"] == "manual"


def test_same_title_new_video_replaces_old(env):
    addsong.submit("https://youtu.be/AAAAAAAAAAA", "偶像", run_now=True)
    j = addsong.submit("https://youtu.be/BBBBBBBBBBB", "偶像", run_now=True)
    rows = db.connect().execute("SELECT source_id FROM tracks WHERE title='偶像'").fetchall()
    assert [r["source_id"] for r in rows] == ["yt:BBBBBBBBBBB"] and "置き換え" in j["message"]


def test_same_video_is_not_downloaded_twice_and_rename_follows(env):
    addsong.submit("https://youtu.be/AAAAAAAAAAA", "ぐうぞう", None, ["A", "B", "ぐうぞう"], run_now=True)
    addsong.submit("https://www.youtube.com/watch?v=AAAAAAAAAAA", "偶像", run_now=True)
    con = db.connect()
    assert env["calls"]["download"] == 1
    assert [r["title"] for r in con.execute("SELECT title FROM tracks")] == ["偶像"]
    assert db.list_routes(con)[0]["leaf"] == "偶像"


def test_errors_are_reported(env, monkeypatch):
    with pytest.raises(ValueError):
        addsong.submit("https://example.com/x", "x")
    with pytest.raises(ValueError):
        addsong.submit("https://youtu.be/AAAAAAAAAAA", "x", route=["x", "x", "y"])
    monkeypatch.setattr(addsong, "_download", lambda vid, hook: (_ for _ in ()).throw(RuntimeError("Video unavailable\nmore")))
    j = addsong.submit("https://youtu.be/CCCCCCCCCCC", "y", run_now=True)
    assert j["stage"] == "error" and j["error"] == "Video unavailable"


def test_api_add_lookup_routes(env):
    from backend.app import app
    c = app.test_client()
    r = c.post("/api/add/lookup", json={"url": "https://youtu.be/TESTVIDEO01"}).get_json()
    assert r["title"] == "偶像" and r["existing"] is None and r["duration"] == 213
    assert c.post("/api/add/lookup", json={"url": "nope"}).status_code == 400
    assert c.post("/api/add", json={"url": "https://youtu.be/TESTVIDEO01", "title": ""}).status_code == 400
    j = c.post("/api/add", json={"url": "https://youtu.be/TESTVIDEO01", "title": "偶像",
                                 "route": ["赤と冬", "RUNNER", "偶像"]})
    assert j.status_code == 202
    addsong._queue.join()                     # 裏の処理が終わるまで待つ
    jobs = c.get("/api/add").get_json()["jobs"]
    assert jobs[0]["stage"] == "done" and jobs[0]["title"] == "偶像"
    routes = c.get("/api/routes").get_json()
    app_routes = [r for r in routes if r["source"] == "app"]
    assert app_routes[-1]["chain"] == ["赤と冬", "RUNNER", "偶像"] and app_routes[-1]["missing"] == ["赤と冬", "RUNNER"]
    # 画面からルートだけ足す・消す
    assert c.post("/api/routes", json={"chain": ["偶像", "RUNNER", "赤と冬"]}).get_json()["new"]
    assert c.post("/api/routes", json={"chain": ["偶像", "", "赤と冬"]}).status_code == 400
    rid = [r for r in c.get("/api/routes").get_json() if r["source"] == "app"][-1]["route_id"]
    assert c.delete(f"/api/routes/{rid}").status_code == 200
    assert c.delete(f"/api/routes/{rid}").status_code == 404
