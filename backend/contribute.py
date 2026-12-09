"""問い合わせと、学習データの提供（使う人 → 開発者のスプレッドシート）。

- 問い合わせ: 画面の「☰ → 問い合わせ」で書いたものを送る（同意の設定に関係なく、送るボタンを押したときだけ）
- 学習データの提供: 使う人が「送ってよい」を選んだときだけ、次のものを送る（音源・ファイル名・個人の情報は送らない）
    check     構成を直して保存した（曲名・アーティスト・直した区切りとラベル・その曲の解析結果の数値）
    tempo     拍（BPM・小節頭）を直した（直した値と、自動の拍の数値）
    feedback  つなぎ目の「良い／微妙」（つなぎ目の特徴の数値。曲は番号だけ）
    reasons   あとから足した「微妙」の理由
  開発者はこれを集めて（`python -m backend.cli contribute-pull`）学び直し、次の版の同梱モデルにする。

送り先は開発者のシートの Apps Script（sheets/collect.gs）のウェブアプリ。URL は backend/contribute_endpoint.txt
（配布するときに開発者が入れる）か、環境変数 AUTODJ_CONTRIBUTE_URL。空なら何も送らない。
送れなかったものは data/outbox/ に残し、あとで（10 分ごと・次の起動時）送り直す。
"""
import json
import os
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from .config import ANALYZER_VERSION, DATA_DIR

STATE = DATA_DIR / "contribute.json"
OUTBOX = DATA_DIR / "outbox"
ENDPOINT_FILE = Path(__file__).resolve().parent / "contribute_endpoint.txt"
RETRY_MIN = 10
MAX_INQUIRY = 4000

_lock = threading.Lock()
_send_lock = threading.Lock()
_thread = None
_last = {"time": None, "ok": None, "error": None, "sent": 0}

# 画面の同意の説明（そのまま出す）
CONSENT_TEXT = ("直した構成・拍と、つなぎ目の「良い／微妙」を、開発者に送って AutoDJ の学習に使ってもよいですか？"
                "送るのは 曲名・アーティストと解析した数値だけで、音源やファイル、あなたの名前などは送りません。"
                "あとから「☰ → 問い合わせ・データの提供」で変えられます。")


def endpoint():
    url = os.environ.get("AUTODJ_CONTRIBUTE_URL", "").strip()
    if not url and ENDPOINT_FILE.exists():
        lines = [x.strip() for x in ENDPOINT_FILE.read_text(encoding="utf-8").splitlines()]
        url = next((x for x in lines if x.startswith("https://")), "")
    return url


def _state():
    try:
        s = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    return {"share": s.get("share"), "client": s.get("client"), "sent": int(s.get("sent") or 0)}


def _save_state(**kw):
    with _lock:
        s = _state()
        s.update(kw)
        if not s.get("client"):
            s["client"] = uuid.uuid4().hex[:12]     # 使う人ごとの番号（名前などとは結びつかない）
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
        return s


def client_id():
    s = _state()
    return s["client"] or _save_state()["client"]


def status():
    s = _state()
    with _lock:
        last = dict(_last)
    return {"share": s["share"], "asked": s["share"] is not None, "enabled": bool(endpoint()),
            "queued": len(list(OUTBOX.glob("*.json"))) if OUTBOX.exists() else 0,
            "sent_total": s["sent"], "last": last, "consent_text": CONSENT_TEXT}


def set_share(share):
    _save_state(share=bool(share))
    if not share and OUTBOX.exists():              # 「送らない」にしたら、まだ送っていない学習データも消す
        for p in OUTBOX.glob("*.json"):
            try:
                if json.loads(p.read_text(encoding="utf-8")).get("kind") != "inquiry":
                    p.unlink()
            except (OSError, ValueError):
                p.unlink(missing_ok=True)
    elif share:
        send_soon()
    return status()


def _enqueue(kind, payload):
    item = {"kind": kind, "client": client_id(), "id": uuid.uuid4().hex[:12],
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "app_version": ANALYZER_VERSION, "payload": payload}
    OUTBOX.mkdir(parents=True, exist_ok=True)
    p = OUTBOX / f"{time.time_ns():020d}_{item['id']}.json"      # 名前の順 = 作った順（古い順に送る）
    p.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
    send_soon()
    return item


def _sharing():
    return _state()["share"] is True and bool(endpoint())


# ---------- 送るもの ----------
def inquiry(text, email="", category="", context=None):
    """問い合わせを送る（送れなくても outbox に残して送り直す）。戻り値: 受付番号"""
    text = (text or "").strip()
    if not text:
        raise ValueError("内容を書いてください")
    if len(text) > MAX_INQUIRY:
        raise ValueError(f"内容は {MAX_INQUIRY} 文字までにしてください")
    if not endpoint():
        raise RuntimeError("この AutoDJ には問い合わせの送り先が設定されていません（配布元の README を見てください）")
    item = _enqueue("inquiry", {"text": text, "email": (email or "").strip()[:200], "category": (category or "")[:40],
                                "context": context if isinstance(context, dict) else {}})
    return item["id"]


def _track_meta(con, tid):
    r = con.execute("SELECT title, artist, duration FROM tracks WHERE id=?", (int(tid),)).fetchone()
    return {"title": r["title"], "artist": r["artist"] or "", "duration": r["duration"]} if r else None


def on_check(entry):
    """構成を直して保存したとき（checks.save の戻り値）"""
    if not _sharing():
        return
    from .db import connect
    from .library import load_analysis
    a = load_analysis(entry["track_id"])
    meta = _track_meta(connect(), entry["track_id"])
    if a is None or meta is None:
        return
    _enqueue("check", {**meta, "sections": entry["sections"], "end": entry["end"], "vs_auto": entry.get("vs_auto"),
                       "analysis": a})


def on_tempo(entry):
    """拍を直して保存したとき（checks.save_tempo の戻り値）"""
    if not _sharing():
        return
    from .db import connect
    meta = _track_meta(connect(), entry["track_id"]) or {}
    _enqueue("tempo", {**meta, "tempo": {k: v for k, v in entry.items() if k not in ("source_id",)}})


def on_feedback(entry):
    """つなぎ目の評価（linkmodel.record の戻り値）"""
    if _sharing():
        _enqueue("feedback", {"entry": entry})


def on_reasons(feedback_id, k, reasons):
    if _sharing():
        _enqueue("reasons", {"feedback_id": feedback_id, "k": k, "reasons": reasons})


# ---------- 送る ----------
def _post(item, url):
    body = json.dumps(item, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    # Apps Script は 302 で結果へ飛ばす（urllib は GET で追いかける。受け取りは最初の POST で済んでいる）
    with urllib.request.urlopen(req, timeout=90) as r:
        text = r.read().decode("utf-8", "replace")
    try:
        res = json.loads(text)
    except ValueError:
        raise RuntimeError("送り先から JSON 以外が返りました") from None
    if not res.get("ok"):
        raise RuntimeError(res.get("error") or "受け付けられませんでした")
    return res


def send_pending(log=print):
    """outbox を古い順に送る（送っているあいだに増えた分も続けて送る）。戻り値: 送れた数"""
    url = endpoint()
    if not url or not OUTBOX.exists():
        return 0
    if not _send_lock.acquire(blocking=False):
        return 0
    sent = 0
    try:
        tried = set()
        while True:
            todo = [p for p in sorted(OUTBOX.glob("*.json")) if p.name not in tried]
            if not todo:
                break
            n, failed = _send_files(todo, url, tried, log)
            sent += n
            if failed:
                break
        if sent:
            _save_state(sent=_state()["sent"] + sent)
            with _lock:
                _last.update(time=time.time(), ok=True, error=None, sent=sent)
    finally:
        _send_lock.release()
    return sent


def _send_files(paths, url, tried, log):
    """戻り値: (送れた数, 途中で送れなかったか)"""
    n = 0
    for p in paths:
        tried.add(p.name)
        try:
            item = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            p.unlink(missing_ok=True)
            continue
        if item.get("kind") != "inquiry" and _state()["share"] is not True:
            p.unlink(missing_ok=True)              # 送らない設定に変えたあと
            continue
        try:
            _post(item, url)
        except Exception as e:                     # ネットが切れている等。次の回に送り直す
            with _lock:
                _last.update(time=time.time(), ok=False, error=str(e))
            log(f"送れませんでした（あとで送り直します）: {e}")
            return n, True
        p.unlink(missing_ok=True)
        n += 1
    return n, False


def send_soon():
    threading.Thread(target=send_pending, kwargs={"log": lambda *a: None}, name="contribute", daemon=True).start()


def start(log=print):
    """起動中、送れなかったものを定期的に送り直す"""
    global _thread
    if _thread and _thread.is_alive():
        return

    def loop():
        while True:
            send_pending(log)
            time.sleep(RETRY_MIN * 60)
    _thread = threading.Thread(target=loop, name="contribute-retry", daemon=True)
    _thread.start()
