"""ほかの人から集まった学習データ（開発者が使う）。

  python -m backend.cli contribute-pull --setup "受付のウェブアプリの URL" "取り出しの合言葉"   最初の1回
  python -m backend.cli contribute-pull           受付のシート（sheets/collect.gs）から新しい分を取ってくる
  python -m backend.cli learn                     自分の正解 ＋ 集まった正解で学び直す（このファイルの songs() など）
  python -m backend.cli learn-links               つなぎ目の重みも、集まった「良い／微妙」込みで学び直す
  python -m backend.cli models-bundle             学び直したモデルを、配布用の同梱モデルにする

data/collected/items/ に1件1ファイル。同じ人が同じ曲を何度も直したら、最後のものだけ使う。
自分の PC から送ったもの（同じ「使う人の番号」）は、手元に本物があるので使わない。
"""
import json
import urllib.parse
import urllib.request

from .config import DATA_DIR

DIR = DATA_DIR / "collected"
ITEMS = DIR / "items"
ADMIN = DATA_DIR / "contribute_admin.json"


# ---------- 取ってくる ----------
def admin_config():
    try:
        c = json.loads(ADMIN.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return c if c.get("url") and c.get("key") else None


def save_admin(url, key):
    ADMIN.parent.mkdir(parents=True, exist_ok=True)
    old = admin_config() or {}
    ADMIN.write_text(json.dumps({**old, "url": url.strip(), "key": key.strip()}, indent=1), encoding="utf-8")


def pull(log=print, limit=20):
    """新しい分を取ってくる。戻り値: 取ってきた件数（種類ごと）"""
    c = admin_config()
    if not c:
        raise RuntimeError('まだ設定がありません: contribute-pull --setup "URL" "取り出しの合言葉"')
    ITEMS.mkdir(parents=True, exist_ok=True)
    after = int(c.get("after") or 1)
    counts = {}
    while True:
        q = urllib.parse.urlencode({"key": c["key"], "after": after, "limit": limit})
        with urllib.request.urlopen(f"{c['url']}?{q}", timeout=120) as r:
            res = json.loads(r.read().decode("utf-8"))
        if not res.get("ok"):
            raise RuntimeError(res.get("error") or "取り出せませんでした")
        for it in res["items"]:
            d = it.get("data")
            if not d:
                log(f"  {it['row']} 行目: 中身が読めないので飛ばします")
                continue
            (ITEMS / f"{it['row']:06d}_{d['kind']}_{d['id']}.json").write_text(json.dumps(d, ensure_ascii=False),
                                                                             encoding="utf-8")
            counts[d["kind"]] = counts.get(d["kind"], 0) + 1
        after = res["next"]
        save_admin_after(after)
        if res.get("done") or not res["items"]:
            break
    return counts


def save_admin_after(after):
    c = admin_config() or {}
    c["after"] = int(after)
    ADMIN.write_text(json.dumps(c, indent=1), encoding="utf-8")


# ---------- 学習で使う ----------
def _items(kind):
    if not ITEMS.exists():
        return []
    try:
        from .contribute import _state
        me = _state()["client"]
    except Exception:
        me = None
    out = []
    for p in sorted(ITEMS.glob(f"*_{kind}_*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("kind") == kind and d.get("client") != me and isinstance(d.get("payload"), dict):
            out.append(d)
    return out


def _latest_per_song(items):
    last = {}
    for d in items:                                   # 古い順に並んでいるので、後のもので上書き
        p = d["payload"]
        last[(d["client"], p.get("title"), p.get("artist"))] = d
    return list(last.values())


def songs():
    """直した構成 → [(key, 曲名, 解析結果, {"sections", "end", "source": "check"})]"""
    out = []
    for d in _latest_per_song(_items("check")):
        p = d["payload"]
        a = p.get("analysis")
        if not isinstance(a, dict) or not a.get("structure") or not p.get("sections"):
            continue
        key = f"集めた:{d['client']}:{p.get('title')}"
        out.append((key, p.get("title") or "?", a, {"sections": p["sections"], "end": p.get("end"), "source": "check"}))
    return out


def tempos():
    """直した拍 → checks.all_tempos() の値と同じ形のリスト"""
    return [d["payload"]["tempo"] for d in _latest_per_song(_items("tempo")) if isinstance(d["payload"].get("tempo"), dict)]


def feedback():
    """つなぎ目の評価 → linkmodel.load_feedback() と同じ形のリスト（あとから足した「微妙」の理由も入れる）"""
    recs = {}
    for d in _items("feedback"):
        e = d["payload"].get("entry")
        if isinstance(e, dict) and e.get("links"):
            recs[(d["client"], e.get("id"))] = e
    for d in _items("reasons"):
        p = d["payload"]
        e = recs.get((d["client"], p.get("feedback_id")))
        if e:
            for l in e["links"]:
                if l.get("k") == p.get("k"):
                    l["reasons"] = list(p.get("reasons") or [])
    return list(recs.values())


def summary():
    return {"songs": len(songs()), "tempos": len(tempos()), "feedback": len(feedback()),
            "clients": len({d["client"] for k in ("check", "tempo", "feedback") for d in _items(k)})}
