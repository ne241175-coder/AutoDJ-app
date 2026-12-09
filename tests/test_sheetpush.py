"""アプリで足した曲をシートに書き足す（backend/sheetpush.py）の安全装置"""
import json

from backend import db, sheetpush, teamsheet


def _env(tmp_path, monkeypatch, csv_text, n_tracks):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.sqlite3")
    monkeypatch.setattr(sheetpush, "SHEET_DIR", tmp_path)
    monkeypatch.setattr(sheetpush, "PUSHED", tmp_path / "pushed.json")
    monkeypatch.setattr(sheetpush, "CONFIG", tmp_path / "push.json")
    (tmp_path / "team_songs.csv").write_text(csv_text, encoding="utf-8")
    real = teamsheet.team_songs
    monkeypatch.setattr(teamsheet, "team_songs", lambda path=None: real(tmp_path / "team_songs.csv"))
    con = db.connect()
    for i in range(n_tracks):
        con.execute("INSERT INTO tracks (title, source_url, source_id, file_path, added_at, analyzed_at, genre)"
                    " VALUES (?, ?, ?, 'x', 'now', 'now', 'J-pop')", (f"曲{i}", f"https://youtu.be/{i:011d}", f"yt:{i}"))
    con.commit()
    return con


def test_missing_title_header_still_reads_column_a(tmp_path):
    p = tmp_path / "s.csv"
    p.write_text(",ジャンル1（メイン）,ジャンル2,ジャンル3,x,y,YouTube\nA,J-pop,,,,,https://youtu.be/a\n", encoding="utf-8")
    assert [s["title"] for s in teamsheet.team_songs(p)] == ["A"]


def test_only_songs_missing_from_sheet_are_pending(tmp_path, monkeypatch):
    con = _env(tmp_path, monkeypatch, "曲名,ジャンル1,ジャンル2,ジャンル3,a,b,YouTube\n曲0,J-pop,,,,,u\n曲1,J-pop,,,,,u\n", 3)
    assert [r["title"] for r in sheetpush.pending(con)] == ["曲2"]


def test_nothing_is_pending_when_sheet_list_reads_empty(tmp_path, monkeypatch):
    """曲リストが読めない（行はあるのに曲が0）ときに、全曲を「シートに無い」と思って書き足さない"""
    con = _env(tmp_path, monkeypatch, "x,ジャンル1\n,J-pop\n", 5)
    assert sheetpush.pending(con) == []


def test_too_many_songs_are_not_pushed_automatically(tmp_path, monkeypatch):
    con = _env(tmp_path, monkeypatch, "曲名,ジャンル1,ジャンル2,ジャンル3,a,b,YouTube\n別の曲,J-pop,,,,,u\n", sheetpush.MAX_AUTO + 1)
    sheetpush.save_config("http://127.0.0.1:9/exec", "t")
    sent = []
    monkeypatch.setattr(sheetpush, "_post", lambda songs, cfg: sent.append(songs) or {"ok": True, "added": []})
    assert sheetpush.push_pending(con, log=lambda *a: None) == []
    assert sent == [] and "多すぎる" in sheetpush.status()["error"]
    sheetpush.push_pending(con, log=lambda *a: None, limit=None)        # sheet-push --all
    assert len(sent[0]) == sheetpush.MAX_AUTO + 1
    assert len(json.loads((tmp_path / "pushed.json").read_text())) == sheetpush.MAX_AUTO + 1
