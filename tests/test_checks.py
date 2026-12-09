"""画面で確かめた構成（backend/checks.py・/api/check）"""
import json

import pytest

from backend import checks, db, library


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(library, "ANALYSIS_DIR", tmp_path)
    monkeypatch.setattr(checks, "CHECK_DIR", tmp_path / "checks")
    con = db.connect()
    con.execute("INSERT INTO tracks (title, source_id, file_path, added_at, analyzed_at) VALUES ('曲', 'yt:A', 'x', 'now', 'now')")
    con.commit()
    auto = [{"start": 0.0, "end": 20.0, "role": "intro"}, {"start": 20.0, "end": 50.0, "role": "verse"},
            {"start": 50.0, "end": 80.0, "role": "chorus"}, {"start": 80.0, "end": 100.0, "role": "outro"}]
    (tmp_path / "1.json").write_text(json.dumps({"duration": 120.0, "bars": [i * 2.0 for i in range(60)],
                                                 "tempo": {"bpm": 120}, "structure": {"sections": auto}}))
    return con


def test_save_normalizes_and_compares_with_auto(env):
    e = checks.save(1, [{"start": 50.5, "label": "サビ"}, {"start": 0, "label": "イントロ"},
                        {"start": 30, "label": "A"}], end=100, con=env)
    assert [s["start"] for s in e["sections"]] == [0, 30, 50.5]
    assert [s["role"] for s in e["sections"]] == ["intro", "verse", "chorus"]
    assert e["sections"][-1]["end"] == 100
    # 自動の区切り 20/50/80 のうち 50 だけがそのまま（±3秒）、30 は足した
    assert e["vs_auto"] == {"auto": 3, "checked": 2, "kept": 1, "removed": 2, "added": 1, "f": pytest.approx(0.4)}
    assert checks.tsv(e).splitlines() == ["曲\tイントロ\t0:00", "\tA\t0:30", "\tサビ\t0:50", "\t終了\t1:40"]


@pytest.mark.parametrize("secs, end, msg", [
    ([{"start": 0, "label": "サビ"}], 100, "2つ以上"),
    ([{"start": 0, "label": "サビ"}, {"start": 10, "label": "なにか"}], 100, "使えません"),
    ([{"start": 0, "label": "A"}, {"start": 130, "label": "B"}], None, "外"),
    ([{"start": 0, "label": "A"}, {"start": 10, "label": "B"}], 5, "終了"),
    ([{"start": 0, "label": "A"}, {"start": 10, "label": "B"}, {"start": 10.2, "label": "B"}], 100, "近すぎ"),
])
def test_save_rejects_bad_input(env, secs, end, msg):
    with pytest.raises(ValueError, match=msg):
        checks.save(1, secs, end=end, con=env)


def test_all_checks_skips_reimported_song(env):
    checks.save(1, [{"start": 0, "label": "A"}, {"start": 30, "label": "サビ"}], end=90, con=env)
    got = checks.all_checks(env)
    assert got["曲"]["source"] == "check" and got["曲"]["end"] == 90
    env.execute("UPDATE tracks SET source_id='yt:B' WHERE id=1")
    env.commit()
    assert checks.all_checks(env) == {}


def test_checked_sections_are_not_shifted():
    from backend.align import aligned_sections
    song = {"source": "check", "sections": [{"start": 0.0, "end": 10.0}, {"start": 10.0, "end": 20.0}], "end": 20.0}
    secs, off = aligned_sections(song, {"structure": {}, "bars": [], "duration": 20})
    assert off == 0.0 and [s["start"] for s in secs] == [0.0, 10.0]


def test_check_api(env):
    from backend.app import app
    c = app.test_client()
    d = c.get("/api/check/1").get_json()
    assert d["title"] == "曲" and len(d["auto"]) == 4 and d["check"] is None and "サビ" in d["labels"]
    r = c.post("/api/check/1", json={"sections": [{"start": 0, "label": "A"}, {"start": 50, "label": "サビ"}], "end": 100})
    assert r.status_code == 200 and r.get_json()["tsv"].startswith("曲\tA\t0:00")
    assert c.get("/api/check/1").get_json()["check"]["sections"][1]["label"] == "サビ"
    assert c.post("/api/check/1", json={"sections": []}).status_code == 400
    assert c.post("/api/check/99", json={"sections": [{"start": 0, "label": "A"}, {"start": 5, "label": "B"}]}).status_code == 404
    assert c.delete("/api/check/1").get_json()["ok"] is True


# ---------- 拍の直し（data/checks/<id>.tempo.json） ----------
def test_tempo_save_load_and_ignored_by_structure_checks(env):
    t = checks.save_tempo(1, 128, 0.52, con=env)
    assert t["bpm"] == 128 and t["downbeat"] == 0.52 and t["auto_bpm"] == 120
    assert checks.load_tempo(1)["bpm"] == 128
    assert checks.load_tempo(1, "yt:A") is not None and checks.load_tempo(1, "yt:B") is None
    assert checks.all_checks(env) == {}          # 拍のファイルを構成として読まない
    checks.save(1, [{"start": 0, "label": "A"}, {"start": 30, "label": "サビ"}], end=90, con=env)
    assert list(checks.all_checks(env)) == ["曲"]
    assert set(checks.all_tempos(env)) == {1}
    assert checks.delete_tempo(1) and checks.load_tempo(1) is None


@pytest.mark.parametrize("bpm, down, msg", [(20, 0, "40〜260"), (128, 500, "外"), ("x", 0, "数で")])
def test_tempo_rejects_bad_input(env, bpm, down, msg):
    with pytest.raises(ValueError, match=msg):
        checks.save_tempo(1, bpm, down, con=env)


def test_override_grid_makes_bars_from_downbeat():
    import numpy as np
    from backend.analysis.pipeline import override_grid
    beats, bpm, db_ = override_grid({"bpm": 120, "downbeat": 1.25}, 10.0)
    assert bpm == 120 and np.allclose(np.diff(beats), 0.5)
    assert beats[0] == pytest.approx(0.25) and 1.25 in np.round(db_["downbeats"], 6)
    assert np.allclose(np.diff(db_["downbeats"]), 2.0) and db_["meter"] == 4


def test_tempo_api_saves_and_requests_reanalysis(env, monkeypatch):
    from backend import relearn
    from backend.app import app
    calls = []
    monkeypatch.setattr(relearn, "request_reanalyze", lambda tid, **k: calls.append(tid) or True)
    app.config["AUTO_LEARN"] = True
    try:
        c = app.test_client()
        r = c.post("/api/check/1/tempo", json={"bpm": 128, "downbeat": 0.5})
        assert r.status_code == 200 and r.get_json()["tempo"]["bpm"] == 128 and calls == [1]
        assert c.post("/api/check/1/tempo", json={"bpm": 999, "downbeat": 0.5}).status_code == 400
        assert c.delete("/api/check/1/tempo").get_json()["ok"] and calls == [1, 1]
    finally:
        app.config.pop("AUTO_LEARN", None)


def test_relearn_runs_once_more_when_asked_while_running(monkeypatch):
    from backend import learn as learn_mod
    from backend import relearn
    n = []

    def fake_learn(log=print, **k):
        n.append(1)
        if len(n) == 1:              # 学び直しの途中で、もう1曲保存された
            assert relearn.request_learn("2曲目") is False
        log("ok")
    monkeypatch.setattr(learn_mod, "learn", fake_learn)
    monkeypatch.setattr(relearn, "_summary", lambda: {"n_songs": 1})
    monkeypatch.setattr(relearn, "_refresh_app", lambda: None)
    assert relearn.request_learn("1曲目", sync=True)
    st = relearn.status()
    assert len(n) == 2 and not st["running"] and st["error"] is None and st["summary"] == {"n_songs": 1}


# ---------- みんなで分担するときの「作業中」の印（backend/claims.py） ----------
def test_claims_expire_and_release(monkeypatch):
    from backend import claims
    monkeypatch.setattr(claims, "_claims", {})
    t = [1000.0]
    monkeypatch.setattr(claims.time, "time", lambda: t[0])
    assert claims.claim(5, "あ")["other"] is None
    assert claims.claim(5, "い")["other"] == "あ"          # 後から開いた人に、先にいた人を知らせる
    t[0] += 60
    assert claims.all_claims() == {5: {"name": "い", "minutes": 1}}
    assert claims.release(5, "あ") is False and claims.release(5, "い") is True
    claims.claim(6, "う")
    t[0] += claims.CLAIM_MIN * 60 + 1
    assert claims.all_claims() == {}
    with pytest.raises(ValueError):
        claims.claim(7, "  ")


def test_check_list_shows_progress_and_claims_and_save_releases(env, monkeypatch):
    from backend import claims
    from backend.app import app
    monkeypatch.setattr(claims, "_claims", {})
    app.config["AUTO_LEARN"] = False
    try:
        c = app.test_client()
        assert c.post("/api/check/1/claim", json={"name": "たろう"}).get_json()["other"] is None
        assert c.post("/api/check/1/claim", json={"name": "はなこ"}).get_json()["other"] == "たろう"
        assert c.post("/api/check/1/claim", json={}).status_code == 400
        lst = c.get("/api/check").get_json()
        assert lst["progress"] == {"total": 1, "done": 0, "left": 1}
        assert lst["songs"][0]["claim"]["name"] == "はなこ"
        c.post("/api/check/1", json={"sections": [{"start": 0, "label": "A"}, {"start": 50, "label": "サビ"}], "end": 100})
        lst = c.get("/api/check").get_json()
        assert lst["progress"] == {"total": 1, "done": 1, "left": 0} and lst["songs"][0]["claim"] is None
    finally:
        app.config.pop("AUTO_LEARN", None)
