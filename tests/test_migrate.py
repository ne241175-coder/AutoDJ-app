"""以前の AutoDJ からの引き継ぎ（backend/migrate.py）"""
import json
import sqlite3

import pytest

from backend import migrate, settings

OLD_SHEET_PY = '''
DEFAULT_SHEET_ID = "OLDSHEET0000000000000000000001"
TABS = {"songs": 111, "videos": 222}
STRUCTURE_SHEET_ID = "OLDSHEET0000000000000000000002"
STRUCTURE_GID = 104
TEAM_SONGS_GID = 0
EXTRA_ARTISTS = {"曲R": "歌手R"}
SHEET_DIR = DATA_DIR / "sheet"
'''


@pytest.fixture
def old(tmp_path, monkeypatch):
    src = tmp_path / "old"
    d = src / "data"
    (d / "audio").mkdir(parents=True)
    (d / "analysis").mkdir()
    (d / "audio" / "x.mp3").write_bytes(b"mp3")
    (d / "audio" / "incoming").mkdir()
    (d / "audio" / "incoming" / "tmp.mp3").write_bytes(b"tmp")
    (d / "analysis" / "1.json").write_text("{}")
    (d / "feedback.jsonl").write_text("{}\n")
    (d / "cache" / "mix").mkdir(parents=True)
    (d / "cache" / "mix" / "m.mp3").write_bytes(b"mix")
    con = sqlite3.connect(d / "autodj.sqlite3")
    con.execute("CREATE TABLE tracks (id INTEGER PRIMARY KEY, title TEXT, file_path TEXT, analysis_path TEXT)")
    con.execute("INSERT INTO tracks VALUES (1, '曲', ?, ?)", (str(d / "audio" / "x.mp3"), str(d / "analysis" / "1.json")))
    con.commit()
    con.close()
    (src / "backend").mkdir()
    (src / "backend" / "sheet.py").write_text(OLD_SHEET_PY, encoding="utf-8")
    new = tmp_path / "new" / "data"
    new.mkdir(parents=True)
    monkeypatch.setattr(migrate, "DATA_DIR", new)
    monkeypatch.setattr(settings, "PATH", new / "settings.json")
    return src, new


def test_settings_from_old_sheet_py(old):
    conf, frm = migrate.settings_from(old[0])
    assert frm == "backend/sheet.py" and conf["sheet_id"].endswith("1") and conf["songs_gid"] == 111
    assert conf["structure_gid"] == 104 and conf["team_songs_gid"] == 0 and conf["link_import"] is True
    assert conf["extra_artists"] == {"曲R": "歌手R"}


def test_dry_run_copies_nothing(old):
    src, new = old
    r = migrate.run(src, dry_run=True, log=lambda m: None)
    assert not r["copied"] and set(r["items"]) == {"audio", "analysis", "autodj.sqlite3", "feedback.jsonl"}
    assert list(new.iterdir()) == []


def test_run_copies_repoints_and_saves_settings(old):
    src, new = old
    r = migrate.run(src, log=lambda m: None)
    assert r["copied"] and r["repointed"] == 1
    assert (new / "audio" / "x.mp3").read_bytes() == b"mp3"
    assert not (new / "audio" / "incoming").exists() and not (new / "cache" / "mix").exists()
    row = sqlite3.connect(new / "autodj.sqlite3").execute("SELECT file_path, analysis_path FROM tracks").fetchone()
    assert row == (str(new / "audio" / "x.mp3"), str(new / "analysis" / "1.json"))
    s = settings.load()
    assert s["sheet_id"] == "OLDSHEET0000000000000000000001" and s["videos_gid"] == 222 and s["link_import"] is True
    assert (src / "data" / "audio" / "x.mp3").exists()                 # 元はそのまま
    with pytest.raises(FileExistsError):
        migrate.run(src, log=lambda m: None)                           # 2回目は --force が要る
    migrate.run(src, force=True, link=False, log=lambda m: None)
    assert settings.load()["link_import"] is False


def test_settings_json_wins(old):
    src, _ = old
    (src / "data" / "settings.json").write_text(json.dumps({"sheet_id": "S" * 25, "link_import": False}))
    conf, frm = migrate.settings_from(src)
    assert frm == "settings.json" and conf == {"sheet_id": "S" * 25, "link_import": False}
