"""問い合わせ・学習データの提供（backend/contribute.py）と、開発者が集めたデータ（backend/collected.py）"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from backend import checks, collected, contribute, db, library, linkmodel


@pytest.fixture
def server():
    """Apps Script のウェブアプリのまね: POST は受け取って 302、GET は ?after= から集めたものを返す"""
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(s):
            got.append(json.loads(s.rfile.read(int(s.headers["Content-Length"]))))
            s.send_response(302)
            s.send_header("Location", "/result")
            s.end_headers()

        def do_GET(s):
            if s.path.startswith("/result"):
                body = {"ok": True}
            else:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(s.path).query)
                if q.get("key") != ["k"]:
                    body = {"ok": False, "error": "合言葉が違います"}
                else:
                    after = int(q["after"][0])
                    items = [{"row": i + 2, "kind": d["kind"], "data": d} for i, d in enumerate(got)][after - 1:after + 1]
                    nxt = after + len(items)
                    body = {"ok": True, "items": items, "next": nxt, "done": nxt >= len(got) + 1}
            s.send_response(200)
            s.end_headers()
            s.wfile.write(json.dumps(body).encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/exec", got
    srv.shutdown()


@pytest.fixture
def song(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(library, "ANALYSIS_DIR", tmp_path)
    monkeypatch.setattr(checks, "CHECK_DIR", tmp_path / "checks")
    con = db.connect()
    con.execute("INSERT INTO tracks (title, artist, source_id, file_path, added_at, analyzed_at, duration)"
                " VALUES ('曲', '歌手', 'yt:A', 'x', 'now', 'now', 120)")
    con.commit()
    auto = [{"start": 0.0, "end": 50.0, "role": "intro"}, {"start": 50.0, "end": 100.0, "role": "chorus"}]
    (tmp_path / "1.json").write_text(json.dumps({"duration": 120.0, "bars": [i * 2.0 for i in range(60)],
                                                 "tempo": {"bpm": 120}, "structure": {"sections": auto}}))
    return con


def _sync_send(monkeypatch):
    monkeypatch.setattr(contribute, "send_soon", lambda: contribute.send_pending(log=lambda *a: None))


def test_nothing_is_sent_without_consent(server, song, monkeypatch):
    url, got = server
    monkeypatch.setenv("AUTODJ_CONTRIBUTE_URL", url)
    _sync_send(monkeypatch)
    assert contribute.status()["asked"] is False
    contribute.on_check(checks.save(1, [{"start": 0, "label": "A"}, {"start": 50, "label": "サビ"}], 100, con=song))
    contribute.on_feedback({"id": "f1", "links": []})
    assert got == [] and contribute.status()["queued"] == 0
    contribute.set_share(False)
    contribute.on_feedback({"id": "f1", "links": []})
    assert got == []


def test_consent_sends_check_tempo_feedback(server, song, monkeypatch):
    url, got = server
    monkeypatch.setenv("AUTODJ_CONTRIBUTE_URL", url)
    _sync_send(monkeypatch)
    contribute.set_share(True)
    contribute.on_check(checks.save(1, [{"start": 0, "label": "A"}, {"start": 50, "label": "サビ"}], 100, con=song))
    contribute.on_feedback({"id": "f1", "links": [{"k": 0, "rating": "bad", "chosen": {"tempo": 1.0}}]})
    contribute.on_reasons("f1", 0, ["beat"])
    assert [g["kind"] for g in got] == ["check", "feedback", "reasons"]
    c = got[0]
    assert c["payload"]["title"] == "曲" and c["payload"]["artist"] == "歌手"
    assert c["payload"]["analysis"]["duration"] == 120.0           # 学習に使う解析の数値
    assert "file_path" not in json.dumps(c) and "source_id" not in json.dumps(c)   # ファイルの場所などは送らない
    assert len({g["client"] for g in got}) == 1
    st = contribute.status()
    assert st["sent_total"] == 3 and st["queued"] == 0


def test_unsent_items_stay_and_are_retried(song, monkeypatch, server):
    url, got = server
    monkeypatch.setattr(contribute, "send_soon", lambda: None)
    monkeypatch.setenv("AUTODJ_CONTRIBUTE_URL", "http://127.0.0.1:9/exec")    # つながらない
    contribute.set_share(True)
    rid = contribute.inquiry("動きません", context={"screen": "play"})
    contribute.on_feedback({"id": "f1", "links": []})
    assert contribute.send_pending(log=lambda *a: None) == 0
    assert contribute.status()["queued"] == 2 and contribute.status()["last"]["ok"] is False
    monkeypatch.setenv("AUTODJ_CONTRIBUTE_URL", url)
    assert contribute.send_pending(log=lambda *a: None) == 2
    assert got[0]["kind"] == "inquiry" and got[0]["id"] == rid and got[0]["payload"]["text"] == "動きません"


def test_turning_sharing_off_drops_unsent_data_but_keeps_inquiries(monkeypatch):
    monkeypatch.setattr(contribute, "send_soon", lambda: None)
    monkeypatch.setenv("AUTODJ_CONTRIBUTE_URL", "http://127.0.0.1:9/exec")
    contribute.set_share(True)
    contribute.inquiry("質問")
    contribute.on_feedback({"id": "f1", "links": []})
    contribute.set_share(False)
    left = [json.loads(p.read_text())["kind"] for p in contribute.OUTBOX.glob("*.json")]
    assert left == ["inquiry"]


def test_inquiry_needs_text_and_endpoint(monkeypatch):
    with pytest.raises(RuntimeError):
        contribute.inquiry("こんにちは")                      # 送り先が無い
    monkeypatch.setenv("AUTODJ_CONTRIBUTE_URL", "http://127.0.0.1:9/exec")
    with pytest.raises(ValueError):
        contribute.inquiry("   ")


def test_pull_and_use_collected_data(server, monkeypatch):
    url, got = server
    # 2人から届いたことにする（同じ人が同じ曲を2回直したら、後の方だけ使う）
    a = {"duration": 100, "bars": [], "structure": {"sections": [{"start": 0}], "bar_features": [[0]]}}
    sec = lambda t: [{"start": 0, "label": "A", "role": "verse"}, {"start": t, "label": "サビ", "role": "chorus"}]  # noqa: E731
    got += [
        {"kind": "check", "client": "u1", "id": "1", "payload": {"title": "X", "artist": "", "sections": sec(30), "end": 90, "analysis": a}},
        {"kind": "check", "client": "u1", "id": "2", "payload": {"title": "X", "artist": "", "sections": sec(40), "end": 90, "analysis": a}},
        {"kind": "check", "client": "u2", "id": "3", "payload": {"title": "Y", "artist": "", "sections": sec(20), "end": 90, "analysis": a}},
        {"kind": "tempo", "client": "u2", "id": "4", "payload": {"title": "Y", "tempo": {"bpm": 120, "auto_bpm": 60}}},
        {"kind": "feedback", "client": "u2", "id": "5", "payload": {"entry": {"id": "f", "links": [{"k": 0, "rating": "bad", "chosen": {}}]}}},
        {"kind": "reasons", "client": "u2", "id": "6", "payload": {"feedback_id": "f", "k": 0, "reasons": ["beat"]}},
        {"kind": "feedback", "client": "me", "id": "7", "payload": {"entry": {"id": "g", "links": []}}},
    ]
    with pytest.raises(RuntimeError):
        collected.pull(log=lambda *a: None)
    collected.save_admin(url, "k")
    contribute._save_state(client="me")             # 自分が送ったものは使わない
    n = collected.pull(log=lambda *a: None, limit=2)
    assert n == {"check": 3, "tempo": 1, "feedback": 2, "reasons": 1}
    assert collected.pull(log=lambda *a: None) == {}     # 2回目は新しいものだけ（無い）
    songs = {t: s for _, t, _, s in collected.songs()}
    assert songs["X"]["sections"][1]["start"] == 40 and songs["X"]["source"] == "check"
    assert set(songs) == {"X", "Y"}
    assert collected.tempos() == [{"bpm": 120, "auto_bpm": 60}]
    fb = collected.feedback()
    assert len(fb) == 1 and fb[0]["links"][0]["reasons"] == ["beat"]
    assert collected.summary() == {"songs": 2, "tempos": 1, "feedback": 1, "clients": 2}


def test_link_learning_includes_collected_feedback(monkeypatch, tmp_path):
    monkeypatch.setattr(linkmodel, "FEEDBACK_PATH", tmp_path / "fb.jsonl")
    monkeypatch.setattr(collected, "feedback", lambda: [{"id": "x", "links": []}] * 4)
    r = linkmodel.learn(path=tmp_path / "m.json")
    assert r["n_feedback"] == 4


def test_collected_songs_reach_structure_learning(monkeypatch, tmp_path):
    from backend import learn, structure_eval
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    secs = [{"start": 0.0, "end": 30.0, "label": "A", "role": "verse"}, {"start": 30.0, "end": 60.0, "label": "サビ", "role": "chorus"}]
    a = {"duration": 60, "structure": {"sections": [{"start": 0}, {"start": 30}], "chorus_features": [[0], [1]], "bar_data": {"x": 1}}}
    monkeypatch.setattr(collected, "songs", lambda: [("集めた:u:X", "X", a, {"sections": secs, "end": 60, "source": "check"})])
    from backend import sheet
    monkeypatch.setattr(sheet, "load_cached", lambda *a, **k: ({}, {}))
    assert [k for k, *_ in learn.collect_chorus_truth()] == ["集めた:u:X"]
    assert [t for _, t, _, _ in structure_eval.truth_songs(need_bar_data=True)] == ["X"]


def test_only_the_host_can_change_consent():
    """--share で同じ Wi-Fi の人が開いているとき、同意を変えられるのは AutoDJ を動かしている PC だけ"""
    from backend.app import app
    c = app.test_client()
    other = {"REMOTE_ADDR": "10.0.0.5"}
    assert c.get("/api/contribute", environ_base=other).get_json()["can_change"] is False
    r = c.post("/api/contribute", json={"share": True}, environ_base=other)
    assert r.status_code == 403 and contribute.status()["share"] is None
    assert c.get("/api/contribute").get_json()["can_change"] is True
    r = c.post("/api/contribute", json={"share": False})
    assert r.status_code == 200 and r.get_json()["share"] is False


def test_password_protects_everything(monkeypatch):
    import base64
    from backend import app as appmod
    monkeypatch.setattr(appmod, "_PASSWORD", "aikotoba")
    c = appmod.app.test_client()
    assert c.get("/api/contribute").status_code == 401
    bad = {"Authorization": "Basic " + base64.b64encode(b"x:wrong").decode()}
    ok = {"Authorization": "Basic " + base64.b64encode(b"x:aikotoba").decode()}
    assert c.get("/api/contribute", headers=bad).status_code == 401
    assert c.get("/api/contribute", headers=ok).status_code == 200
