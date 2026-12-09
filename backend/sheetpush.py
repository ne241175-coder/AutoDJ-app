"""アプリに入れた曲を、「ジャンル横断」シートの「曲リスト」に書き足す（アプリ → シート）。

シートの Apps Script（sheets/autodj.gs の doPost）をウェブアプリとして公開し、その URL と合言葉を
data/sheet_push.json に置くと有効になる（`python -m backend.cli sheet-push --setup URL 合言葉`）。

- 画面・コマンドで曲を追加し終わったとき、すぐ送る
- 送れなかった曲（ネットが切れていた等）は、シートの自動同期（autosync）のたびに送り直す
- 一度送った曲は data/sheet/pushed.json に覚える。シートから人が消した曲を、また書き足したりはしない
"""
import json
import threading
import time
import urllib.request

from .config import DATA_DIR
from .sheet import SHEET_DIR

CONFIG = DATA_DIR / "sheet_push.json"
PUSHED = SHEET_DIR / "pushed.json"
_lock = threading.Lock()
_last = {"time": None, "ok": None, "error": None, "added": []}
MAX_AUTO = 20       # 一度にこれより多く書き足すことになったら、自動ではやらない（シートの読み違いを疑う）


def config():
    try:
        c = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return c if c.get("url") and c.get("token") else None


def save_config(url, token):
    CONFIG.write_text(json.dumps({"url": url.strip(), "token": token.strip()}, ensure_ascii=False, indent=1),
                      encoding="utf-8")


def status():
    with _lock:
        return {"enabled": config() is not None, **_last}


def _pushed():
    try:
        return set(json.loads(PUSHED.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def _remember(titles):
    SHEET_DIR.mkdir(parents=True, exist_ok=True)
    PUSHED.write_text(json.dumps(sorted(_pushed() | set(titles)), ensure_ascii=False, indent=0), encoding="utf-8")


def _row(r):
    genres = [g.strip() for g in (r["genre"] or "").split(",") if g.strip()]
    url = r["source_url"] if (r["source_url"] or "").startswith("http") else ""
    return {"title": r["title"], "url": url, "genres": genres[:3] or ["J-pop"],
            "memo": f"AutoDJ で追加（{time.strftime('%Y-%m-%d')}）"}


def _post(songs, cfg):
    body = json.dumps({"token": cfg["token"], "songs": songs}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(cfg["url"], data=body, headers={"Content-Type": "application/json"})
    # Apps Script は 302 で結果のページへ飛ばす（urllib は GET で追いかける。書き込みは最初の POST で済んでいる）
    with urllib.request.urlopen(req, timeout=60) as r:
        text = r.read().decode("utf-8", "replace")
    try:
        res = json.loads(text)
    except ValueError:
        raise RuntimeError("シートから JSON 以外が返りました（ウェブアプリのアクセスを「全員」にしているか確認）") from None
    if not res.get("ok"):
        raise RuntimeError(res.get("error") or "シートが受け付けませんでした")
    return res


def pending(con):
    """アプリにあって、シートの曲リストに無く、まだ送っていない曲。
    シートの曲リストをまだ読めていなければ（タブが未設定・取り込み前）、何も送らない（全曲を二重に足さないように）"""
    from .teamsheet import team_songs
    if not (SHEET_DIR / "team_songs.csv").exists():
        return []
    songs = team_songs()
    if not songs:
        return []           # 曲リストが1曲も読めない（見出しが崩れた等）。全曲を書き足さないように止める
    on_sheet = {s["title"] for s in songs}
    done = _pushed()
    rows = con.execute("SELECT * FROM tracks WHERE analyzed_at IS NOT NULL ORDER BY id").fetchall()
    return [r for r in rows if r["title"] not in on_sheet and r["title"] not in done]


def push_pending(con=None, log=print, limit=MAX_AUTO):
    """送っていない曲をまとめてシートへ。戻り値: 書き足した曲名（設定が無ければ None）。
    limit 曲より多いときは送らない（コマンドの sheet-push --all で、確かめてから送る）"""
    cfg = config()
    if not cfg:
        return None
    from .db import connect
    con = con or connect()
    rows = pending(con)
    if not rows:
        return []
    if limit is not None and len(rows) > limit:
        msg = (f"シートに無い曲が {len(rows)} 曲あります。多すぎるので自動では書き足しません"
               "（シートの曲リストの見出しなどを確かめて、sheet-push --dry-run → sheet-push --all）")
        with _lock:
            _last.update(time=time.time(), ok=False, error=msg)
        log(msg)
        return []
    try:
        res = _post([_row(r) for r in rows], cfg)
    except Exception as e:
        with _lock:
            _last.update(time=time.time(), ok=False, error=str(e))
        log(f"シートへの書き足しに失敗（次の同期で送り直します）: {e}")
        return []
    # 書き足した曲も、もうシートにあった曲も「送った」ことにする
    _remember([r["title"] for r in rows])
    added = res.get("added") or []
    with _lock:
        _last.update(time=time.time(), ok=True, error=None, added=added)
    if added:
        log(f"シートの曲リストに書き足しました: {', '.join(added)}")
    return added


def push_soon(log=print):
    """曲の追加が終わったとき（画面を待たせないよう別スレッドで）"""
    if config():
        threading.Thread(target=push_pending, kwargs={"log": log}, name="sheetpush", daemon=True).start()
