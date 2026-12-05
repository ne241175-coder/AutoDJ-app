"""配布版の決まり: 設定（data/settings.json）・手元のファイルからの追加・リンクからの追加は有効にしたときだけ"""
import io
import json
import shutil

import numpy as np
import pytest
import soundfile as sf

from backend import addsong, autosync, db, fetch_songs, settings, sheet


@pytest.fixture
def env(tmp_path, monkeypatch):
    audio, ana, sheet_dir, jackets = (tmp_path / n for n in ("audio", "analysis", "sheet", "jackets"))
    for d in (audio, ana, sheet_dir):
        d.mkdir()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(addsong, "AUDIO_DIR", audio)
    monkeypatch.setattr(addsong, "ANALYSIS_DIR", ana)
    monkeypatch.setattr(addsong, "JACKET_DIR", jackets)
    monkeypatch.setattr(fetch_songs, "SHEET_DIR", sheet_dir)
    analyzed = []

    def fake_analyze(tid, con):
        analyzed.append(tid)
        return {"tempo": {"bpm": 120}, "key": {"name": "C major"}}

    monkeypatch.setattr(addsong, "_analyze", fake_analyze)
    return {"tmp": tmp_path, "audio": audio, "analyzed": analyzed}


# ---------- 設定 ----------
def test_defaults_are_safe():
    s = settings.load()
    assert s["link_import"] is False and s["sheet_id"] == "" and s["structure_sheet_id"] == ""
    assert not settings.sheet_configured()


def test_save_parses_sheet_urls():
    s = settings.save({"sheet_id": "https://docs.google.com/spreadsheets/d/abcdefghijklmnopqrstuvwxyz012/edit#gid=5",
                       "songs_gid": "#gid=5", "link_import": 1})
    assert s["sheet_id"] == "abcdefghijklmnopqrstuvwxyz012" and s["songs_gid"] == 5 and s["link_import"] is True
    assert settings.sheet_configured()
    with pytest.raises(ValueError):
        settings.save({"sheet_id": "これはURLではない"})
    with pytest.raises(ValueError):
        settings.save({"unknown": 1})


def test_env_turns_link_import_on(link_on):
    assert settings.load()["link_import"] is True
    settings.require_link_import()


def test_no_sheet_ids_in_code():
    """作者のチームのシートを、配布物から読みに行かない"""
    assert sheet.tabs_to_fetch() == []
    with pytest.raises(RuntimeError, match="設定されていません"):
        sheet.fetch_csv()


def test_sheet_tabs_come_from_settings():
    settings.save({"sheet_id": "S" * 25, "songs_gid": 3, "structure_sheet_id": "T" * 25, "structure_gid": 7})
    assert sheet.tabs_to_fetch() == [("songs", "S" * 25, 3), ("structure", "T" * 25, 7)]


def test_extra_artists_from_settings(tmp_path):
    settings.save({"extra_artists": {"曲R": "歌手R"}})
    p = tmp_path / "songs.csv"
    p.write_text("ルート曲,情報,中間曲,中間情報,曲名,備考,URL\n曲R,,曲S,,曲T,,\n", encoding="utf-8")
    assert sheet.parse_song_list(p)["songs"]["曲R"] == "曲R 歌手R"


def test_missing_sheet_files_are_empty(tmp_path):
    structure, lst = sheet.load(tmp_path / "none")
    assert structure == {} and lst["songs"] == {} and lst["routes"] == []


# ---------- リンクからの追加は有効にしたときだけ ----------
def test_link_import_is_off_by_default(env):
    with pytest.raises(PermissionError, match="設定"):
        addsong.submit("https://youtu.be/AAAAAAAAAAA", "x")
    with pytest.raises(PermissionError):
        addsong.lookup("https://youtu.be/AAAAAAAAAAA")
    from backend.ingest import ingest_urls
    with pytest.raises(PermissionError):
        ingest_urls(["https://youtu.be/AAAAAAAAAAA"], ["J-pop"])


def test_api_returns_403_for_links_and_saves_settings(env):
    from backend.app import app
    c = app.test_client()
    r = c.post("/api/add/lookup", json={"url": "https://youtu.be/AAAAAAAAAAA"})
    assert r.status_code == 403 and r.get_json()["link_disabled"]
    assert c.post("/api/add", json={"url": "https://youtu.be/AAAAAAAAAAA", "title": "x"}).status_code == 403
    g = c.get("/api/settings").get_json()
    assert g["settings"]["link_import"] is False and "規約" in g["link_notice"]
    assert c.post("/api/settings", json={"link_import": True}).get_json()["settings"]["link_import"] is True
    assert c.post("/api/settings", json={"sheet_id": "x"}).status_code == 400
    assert c.get("/api/sync").get_json()["configured"] is False


# ---------- 手元のファイル ----------
@pytest.mark.parametrize("name, want", [
    ("Artist X - 曲Y.mp3", ("曲Y", "Artist X")),
    ("01 曲Y.mp3", ("曲Y", None)),
    ("曲Y.flac", ("曲Y", None)),
])
def test_guess_from_filename(tmp_path, monkeypatch, name, want):
    monkeypatch.setattr(addsong, "_ffprobe", lambda p: {})
    assert addsong.guess_from_file(tmp_path / name, name) == want


def test_add_mp3_file(env, tmp_path):
    src = tmp_path / "Artist X - 曲Y.mp3"
    src.write_bytes(b"ID3 fake mp3")
    j = addsong.submit_file(src, route=None, run_now=True)
    assert j["stage"] == "done", j
    t = db.connect().execute("SELECT * FROM tracks WHERE id=?", (j["track_id"],)).fetchone()
    assert t["title"] == "曲Y" and t["artist"] == "Artist X" and t["source_id"].startswith("file:")
    assert (env["audio"] / f"file_{t['source_id'][5:]}.mp3").read_bytes() == b"ID3 fake mp3"
    assert src.exists()                                    # 手元のファイルは消さない
    # 同じファイルをもう一度足しても、同じ曲のまま
    j2 = addsong.submit_file(src, "曲Y", run_now=True)
    assert j2["track_id"] == j["track_id"]


def test_rejects_non_audio(env, tmp_path):
    p = tmp_path / "memo.txt"
    p.write_text("x")
    with pytest.raises(ValueError, match="音源ファイル"):
        addsong.submit_file(p)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い")
def test_add_wav_is_converted_to_mp3(env, tmp_path):
    src = tmp_path / "曲W.wav"
    sf.write(src, np.zeros(22050, dtype="float32"), 22050)
    j = addsong.submit_file(src, run_now=True)
    assert j["stage"] == "done", j
    t = db.connect().execute("SELECT * FROM tracks WHERE id=?", (j["track_id"],)).fetchone()
    assert t["title"] == "曲W" and t["file_path"].endswith(".mp3")
    assert open(t["file_path"], "rb").read(3) in (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")


def test_api_upload_file(env):
    from backend.app import app
    c = app.test_client()
    data = {"file": (io.BytesIO(b"ID3 fake"), "Artist X - 曲Y.mp3"), "title": "曲Y", "artist": "Artist X",
            "route": json.dumps(["曲A", "曲B", "曲Y"])}
    r = c.post("/api/add/file", data=data, content_type="multipart/form-data")
    assert r.status_code == 202, r.get_json()
    addsong._queue.join()
    job = next(j for j in addsong.jobs() if j["id"] == r.get_json()["id"])
    assert job["stage"] == "done", job
    assert list((env["audio"] / addsong.INCOMING).iterdir()) == []       # 一時ファイルは消える
    assert [(x["root"], x["middle"], x["leaf"]) for x in db.list_routes(db.connect())] == [("曲A", "曲B", "曲Y")]
    bad = c.post("/api/add/file", data={"file": (io.BytesIO(b"x"), "a.txt"), "title": "a"}, content_type="multipart/form-data")
    assert bad.status_code == 400
    g = c.post("/api/add/guess", data={"file": (io.BytesIO(b"x"), "Artist Q - 曲Q.mp3")}, content_type="multipart/form-data")
    assert g.get_json()["title"] == "曲Q"
