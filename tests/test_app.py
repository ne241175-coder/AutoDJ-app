"""Web アプリ（API と画面）の簡単な確認。"""
from backend.app import app


def test_index_and_tracks():
    c = app.test_client()
    r = c.get("/")
    assert r.status_code == 200 and b'id="root"' in r.data
    r = c.get("/api/tracks")
    assert r.status_code == 200 and isinstance(r.get_json(), list)
    assert c.get("/static/vendor/react.production.min.js").status_code == 200


def test_plan_needs_two_songs():
    c = app.test_client()
    r = c.post("/api/plan", json={"songs": [1]})
    assert r.status_code == 400 and "2曲以上" in r.get_json()["error"]


def test_audio_404_for_unknown():
    assert app.test_client().get("/api/audio/999999").status_code == 404


def test_styles_change_overlap():
    from backend.mixplan import apply_styles
    plan = {"items": [{"start": 10, "end": 120, "bpm": 120}, {"start": 30, "end": 150, "bpm": 120},
                      {"start": 20, "end": 140, "bpm": 90}],
            "transitions": [{"in": 30, "tempo_gap": 0.0, "overlap_beats": 4},
                            {"in": 20, "tempo_gap": 0.3, "overlap_beats": 1}]}
    apply_styles(plan, ["fade", "cut"])
    t0, t1 = plan["transitions"]
    assert t0["style"] == "fade" and t0["overlap_beats"] == 16
    assert t1["style"] == "cut" and t1["overlap_beats"] == 0
    apply_styles(plan, [])
    assert all(t["style"] == "auto" for t in plan["transitions"])


def test_render_cut_in(tmp_path):
    import numpy as np
    import soundfile as sf
    from backend.render import render
    sr = 22050
    files = []
    for k, f in enumerate((220.0, 330.0)):
        t = np.arange(sr * 6) / sr
        p = tmp_path / f"s{k}.wav"
        sf.write(p, 0.3 * np.sin(2 * np.pi * f * t), sr)
        files.append(str(p))
    plan = {"items": [{"title": "a", "file": files[0], "start": 0.0, "end": 3.0, "bpm": 120},
                      {"title": "b", "file": files[1], "start": 2.0, "end": 5.0, "bpm": 120}],
            "transitions": [{"in": 2.0, "overlap_beats": 0, "tempo_gap": 0.0}]}
    out, _ = render(plan, tmp_path / "mix.wav")
    y, osr = sf.read(out)
    assert abs(len(y) / osr - 6.0) < 0.05   # 重ならずにそのままつながる（3秒＋3秒）


def test_wave_and_jacket_404():
    c = app.test_client()
    assert c.get("/api/tracks/999999/wave").status_code == 404
    assert c.get("/api/jacket/999999").status_code == 404
    assert c.get("/classic").status_code == 200


def test_render_overlap_from_song_start(tmp_path):
    """入る位置が曲の頭（in=0）でも、重なりの分は無音で埋め、入る曲の頭を二重に鳴らさない"""
    import numpy as np
    import soundfile as sf
    from backend.render import render
    sr = 22050
    files = []
    for k in range(2):
        y = np.zeros(sr * 6)
        if k == 1:
            y[: sr // 10] = 0.5          # 入る曲の頭 0.1 秒だけ音（ここが1回だけ鳴るはず）
        else:
            y[:] = 0.2 * np.sin(2 * np.pi * 220 * np.arange(sr * 6) / sr)
        p = tmp_path / f"s{k}.wav"
        sf.write(p, y, sr)
        files.append(str(p))
    plan = {"items": [{"title": "a", "file": files[0], "start": 0.0, "end": 4.0, "bpm": 120},
                      {"title": "b", "file": files[1], "start": 0.0, "end": 3.0, "bpm": 120}],
            "transitions": [{"in": 0.0, "overlap_beats": 4, "tempo_gap": 0.0}]}   # 4拍 = 2秒重ねる
    out, _ = render(plan, tmp_path / "mix.wav")
    y, osr = sf.read(out)
    assert abs(len(y) / osr - 7.0) < 0.05          # 4秒 + 3秒（重なりは出る曲の最後の2秒に入る曲の「頭の前の無音」）
    loud = np.abs(y).max(axis=1) if y.ndim == 2 else np.abs(y)
    # 入る曲の頭（0.5 の音）は mix の 4.0 秒付近に1回だけ。重なり区間（2〜4秒）には出てこない
    seg = loud[int(2.05 * osr):int(3.95 * osr)]
    assert seg.max() < loud[int(4.0 * osr):int(4.1 * osr)].max()


def test_render_api_needs_two_songs():
    r = app.test_client().post("/api/render", json={"songs": [1]})
    assert r.status_code == 400 and "2曲以上" in r.get_json()["error"]


def test_relocate_fixes_moved_paths(tmp_path, monkeypatch):
    """フォルダを移動して DB の絶対パスが古くなっても、data/audio にあるファイルへ付け替える"""
    from backend import db
    audio, ana = tmp_path / "audio", tmp_path / "analysis"
    audio.mkdir(); ana.mkdir()
    (audio / "x.mp3").write_bytes(b"0")
    (ana / "1.json").write_text("{}")
    monkeypatch.setattr(db, "AUDIO_DIR", audio)
    monkeypatch.setattr(db, "ANALYSIS_DIR", ana)
    con = db.connect(tmp_path / "t.sqlite3")
    con.execute("INSERT INTO tracks(title, file_path, added_at, analysis_path) VALUES ('a', '/old/Desktop/AutoDJ/data/audio/x.mp3', 'now', '/old/x/1.json')")
    con.execute("INSERT INTO tracks(title, file_path, added_at) VALUES ('b', '/old/missing.mp3', 'now')")
    con.commit()
    assert db.relocate(con) == 1
    rows = {r["title"]: r for r in con.execute("SELECT * FROM tracks")}
    assert rows["a"]["file_path"] == str(audio / "x.mp3") and rows["a"]["analysis_path"] == str(ana / "1.json")
    assert rows["b"]["file_path"] == "/old/missing.mp3"      # 見つからないものはそのまま



def test_vj_page_and_data(tmp_path, monkeypatch):
    """VJ 画面と、VJ 用の解析データ（拍・小節・構成・小節ごとの値は 0〜1 にそろえる）"""
    import backend.app as A
    from backend import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(A, "_sheet", lambda: ({}, {}))
    con = db.connect()
    con.execute("INSERT INTO tracks(id, title, artist, file_path, genre, added_at) VALUES(1,'曲V','歌手V','/x','',?)", (db.now(),))
    con.commit()
    n = 8
    ana = {"duration": 16, "beats": [i * 0.5 for i in range(32)], "bars": [i * 2.0 for i in range(n)],
           "tempo": {"bpm": 120, "stable": True, "groove": {"low": [0.5] * 16, "full": [0.5] * 16}},
           "key": {"name": "A minor", "camelot": "8A", "mode": "minor", "tonic": 9},
           "structure": {"sections": [{"role": "chorus", "start": 0, "end": 16}], "bar_energy": list(range(n)),
                         "bar_data": {"perc": [[i] for i in range(n)], "low": list(range(n)),
                                      "vocal4": [[[i] * 3] * 4 for i in range(n)], "chroma": [[0.5] * 12] * n}}}
    monkeypatch.setattr(A, "load_analysis", lambda tid: ana if tid == 1 else None)
    c = app.test_client()
    r = c.get("/vj")
    assert r.status_code == 200 and b"p5.min.js" in r.data
    r.close()
    d = c.get("/api/tracks/1/vj").get_json()
    assert d["bpm"] == 120 and len(d["bars"]) == n and len(d["beats"]) == 32 and d["key"]["camelot"] == "8A"
    assert d["sections"][0]["role"] == "chorus"
    for k in ("energy", "perc", "low", "vocal"):
        assert len(d[k]) == n and min(d[k]) == 0 and max(d[k]) == 1
    assert c.get("/api/tracks/2/vj").status_code == 404
