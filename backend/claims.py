"""「構成を確かめる」で、だれがどの曲を直しているかの印（--share でみんなで分担するとき、同じ曲を二人で直さないように）。

曲を開くと印が付き、保存するか、CLAIM_MIN 分たつと外れる（画面は開いているあいだ数分ごとに付け直す）。
AutoDJ を止めると全部消える（ファイルには残さない）。
"""
import threading
import time

CLAIM_MIN = 20
_lock = threading.Lock()
_claims = {}          # track_id → {"name", "since", "until"}


def _clean(now):
    for k in [k for k, v in _claims.items() if v["until"] < now]:
        del _claims[k]


def claim(tid, name):
    name = (name or "").strip()[:20]
    if not name:
        raise ValueError("名前を入れてください")
    now = time.time()
    with _lock:
        _clean(now)
        cur = _claims.get(int(tid))
        since = cur["since"] if cur and cur["name"] == name else now
        _claims[int(tid)] = {"name": name, "since": since, "until": now + CLAIM_MIN * 60}
        return {"name": name, "since": since, "other": cur["name"] if cur and cur["name"] != name else None}


def release(tid, name=None):
    with _lock:
        cur = _claims.get(int(tid))
        if cur and (name is None or cur["name"] == (name or "").strip()[:20]):
            del _claims[int(tid)]
            return True
    return False


def all_claims():
    now = time.time()
    with _lock:
        _clean(now)
        return {k: {"name": v["name"], "minutes": int((now - v["since"]) // 60)} for k, v in _claims.items()}
