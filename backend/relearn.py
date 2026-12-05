"""人が直したもの（構成・拍）を保存したら、裏で学び直して全曲に反映する（使うほど賢くなる）。

- 構成を保存 → 区切りのモデル・同じ部分のまとめ方・サビの判定を学び直し（learn.learn）、
  解析済みの全曲の構成を付け直す（小節ごとの特徴量が解析結果に残っているので、音源は読まない。1分ほど）
- 拍を直して保存 → その曲だけ解析し直す（直した BPM・小節頭を使う。30秒〜1分）。終わったら構成の学び直しも
学び直しの途中で次の保存があれば、終わってからもう一度だけ学び直す。
"""
import threading
import time

_lock = threading.Lock()
_state = {"running": False, "pending": False, "reason": None, "started_at": None, "finished_at": None,
          "error": None, "log": [], "summary": None, "reanalyzing": {}}


def status():
    with _lock:
        s = dict(_state)
        s["reanalyzing"] = dict(_state["reanalyzing"])
        s["log"] = list(_state["log"])
    return s


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _refresh_app():
    try:
        from . import autosync, recommend
        recommend._cache["key"] = None      # 曲のプロフィール（サビの位置など）を作り直す
        autosync.bump()                     # 画面に曲の一覧を読み直してもらう
    except Exception:
        pass


def _summary():
    from .analysis import chorus_model as cm
    m = cm.load_model()
    import json
    b = None
    try:
        from .analysis.boundary_model import MODEL_PATH
        if MODEL_PATH.exists():
            b = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
    except Exception:
        b = None
    return {"n_songs": (m or {}).get("n_songs") or (b or {}).get("n_songs"),
            "labels_cv": (m or {}).get("cv"), "labels_rule": (m or {}).get("rule"),
            "boundary_cv": (b or {}).get("cv_model_f"), "boundary_rule": (b or {}).get("cv_rule_f")}


def _learn_loop():
    while True:
        lines = []
        err = None
        try:
            from .learn import learn
            learn(log=lines.append, reason=_state.get("reason") or "")
        except Exception as e:          # 正解が少ない・解析が古い など
            err = str(e)
        with _lock:
            _state["log"] = lines[-14:]
            _state["error"] = err
            if not err:
                try:
                    _state["summary"] = _summary()
                except Exception:
                    pass
            if _state["pending"]:
                _state["pending"] = False
                continue
            _state["running"] = False
            _state["finished_at"] = _now()
            break
    _refresh_app()


def request_learn(reason="", sync=False):
    """学び直しを頼む。すでに学び直し中なら、終わってからもう一度。戻り値: 今始めたか"""
    with _lock:
        _state["reason"] = reason
        if _state["running"]:
            _state["pending"] = True
            return False
        _state.update(running=True, pending=False, started_at=_now(), error=None)
    if sync:
        _learn_loop()
    else:
        threading.Thread(target=_learn_loop, daemon=True).start()
    return True


def request_reanalyze(tid, then_learn=True, sync=False):
    """1曲を解析し直す（直した拍を使う）。終わったら学び直しも頼む"""
    tid = int(tid)
    with _lock:
        if _state["reanalyzing"].get(tid) == "running":
            return False
        _state["reanalyzing"][tid] = "running"

    def run():
        try:
            from .library import analyze_track
            analyze_track(tid, force=True)
            res = "done"
        except Exception as e:
            res = f"error: {e}"
        with _lock:
            _state["reanalyzing"][tid] = res
        _refresh_app()
        if then_learn and res == "done":
            request_learn(f"拍を直した曲（{tid}）を解析し直した")
    if sync:
        run()
    else:
        threading.Thread(target=run, daemon=True).start()
    return True
