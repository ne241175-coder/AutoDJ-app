"""画面（☰ →「構成を確かめる」）で、人が聞いて確かめた曲の構成。

自動解析（またはシート）の区切りとラベルを、曲を聞きながら直して保存する。保存したものは
  - 再生計画・おすすめ: シートの構成と同じように使う（シートより優先。取り込んだ音源そのものの時刻なのでズレ補正はしない）
  - 学習（learn）: 区切りとサビの正解に加わる
  - sheet-eval: 正解として採点に入る
data/checks/<track_id>.json に1曲1ファイル。曲を別の動画で取り込み直したら（source_id が変わったら）使わない。

拍の直し（BPM・小節頭）は data/checks/<track_id>.tempo.json。保存するとその曲を解析し直し、
以後の解析（analyze -f など）でもいつもそれを使う。BPM の答え合わせ（evaluate）の正解にもなる。
"""
import json
import time

from .config import DATA_DIR
from .db import connect
from .library import load_analysis

CHECK_DIR = DATA_DIR / "checks"
# ラベル → 役割（sheet.ROLE と同じ）
LABELS = ["イントロ", "A", "B", "サビ", "落ちサビ", "Cメロ", "間奏", "アウトロ", "その他"]


def _path(tid):
    return CHECK_DIR / f"{int(tid)}.json"


def load(tid):
    p = _path(tid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def delete(tid):
    p = _path(tid)
    if p.exists():
        p.unlink()
        return True
    return False


def mtime():
    """確かめた構成が最後に変わった時刻（キャッシュの作り直しの合図）"""
    return CHECK_DIR.stat().st_mtime if CHECK_DIR.exists() else 0.0


def _row(con, tid):
    r = con.execute("SELECT id, title, source_id FROM tracks WHERE id=?", (int(tid),)).fetchone()
    if r is None:
        raise KeyError(f"曲がありません: {tid}")
    return r


def normalize(sections, end, duration):
    """[{start, label}] → 並べ替え・重複除き・範囲の確認をした区間 [{label, role, start, end}]。おかしければ ValueError"""
    from .sheet import ROLE
    secs = []
    for s in sections or []:
        try:
            t = round(float(s["start"]), 3)
        except (KeyError, TypeError, ValueError):
            raise ValueError("区間の開始時刻が読めません")
        label = str(s.get("label") or "").strip()
        if label not in ROLE:
            raise ValueError(f"ラベル「{label}」は使えません（{'・'.join(LABELS)}）")
        if not 0 <= t < duration:
            raise ValueError(f"開始 {t:.1f} 秒が曲の長さ（{duration:.0f} 秒）の外です")
        secs.append({"label": label, "role": ROLE[label], "start": t})
    secs.sort(key=lambda x: x["start"])
    out = []
    for s in secs:
        if out and s["start"] - out[-1]["start"] < 0.5:
            raise ValueError(f"区切りが近すぎます（{s['start']:.1f} 秒）")
        out.append(s)
    if len(out) < 2:
        raise ValueError("区間は2つ以上にしてください")
    end = float(end if end is not None else duration)
    if end <= out[-1]["start"]:
        raise ValueError("「終了」は最後の区間より後にしてください")
    for a, b in zip(out, out[1:]):
        a["end"] = b["start"]
    out[-1]["end"] = round(min(end, duration), 3)
    return out, out[-1]["end"]


def compare(auto_sections, checked):
    """自動の区切りがどれだけそのまま使えたか（±3秒）。戻り値: dict(kept, moved_or_removed, added, chorus_*)"""
    from .evaluate import boundary_prf
    auto = [s["start"] for s in auto_sections][1:]
    ref = [s["start"] for s in checked][1:]
    p, r, f = boundary_prf(auto, ref, tol=3.0)
    kept = round(p * len(auto)) if auto else 0
    return {"auto": len(auto), "checked": len(ref), "kept": kept, "removed": len(auto) - kept,
            "added": len(ref) - round(r * len(ref)) if ref else 0, "f": round(f, 3)}


def save(tid, sections, end=None, con=None):
    con = con or connect()
    r = _row(con, tid)
    a = load_analysis(r["id"])
    if a is None:
        raise RuntimeError("未解析の曲は確かめられません（先に解析してください）")
    secs, end = normalize(sections, end, a["duration"])
    entry = {"track_id": r["id"], "title": r["title"], "source_id": r["source_id"], "sections": secs, "end": end,
             "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "analyzer_version": a.get("analyzer_version"),
             "vs_auto": compare(a["structure"]["sections"], secs)}
    CHECK_DIR.mkdir(parents=True, exist_ok=True)
    _path(r["id"]).write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
    return entry


def all_checks(con=None):
    """{曲名: {"sections", "end", "source": "check"}}（シートの構成と同じ形）。取り込み直した曲のものは除く"""
    if not CHECK_DIR.exists():
        return {}
    con = con or connect()
    rows = {r["id"]: r for r in con.execute("SELECT id, title, source_id FROM tracks")}
    out = {}
    for p in sorted(CHECK_DIR.glob("*.json")):
        if p.name.endswith(".tempo.json"):      # 拍の直し（別ファイル）
            continue
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not c.get("sections"):
            continue
        r = rows.get(c.get("track_id"))
        if r is None or (r["source_id"] or "") != (c.get("source_id") or ""):
            continue
        out[r["title"]] = {"sections": [{**s, "memo": ""} for s in c["sections"]], "end": c["end"],
                           "source": "check", "checked_at": c.get("checked_at")}
    return out


def tsv(entry):
    """シートの「構成」タブに貼れる形（曲名は最初の行だけ・最後に「終了」）"""
    def mmss(t):
        t = int(round(t))
        return f"{t // 60}:{t % 60:02d}"
    rows = [[entry["title"] if i == 0 else "", s["label"], mmss(s["start"])] for i, s in enumerate(entry["sections"])]
    rows.append(["", "終了", mmss(entry["end"])])
    return "\n".join("\t".join(r) for r in rows)


# ---------- 拍の直し ----------
def _tempo_path(tid):
    return CHECK_DIR / f"{int(tid)}.tempo.json"


def load_tempo(tid, source_id=None):
    """人が直した拍 {"bpm", "downbeat", "meter"}。無い・別の動画のものなら None"""
    p = _tempo_path(tid)
    if not p.exists():
        return None
    try:
        t = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if source_id is not None and (t.get("source_id") or "") != (source_id or ""):
        return None
    return t


def save_tempo(tid, bpm, downbeat, meter=4, con=None):
    con = con or connect()
    r = _row(con, tid)
    a = load_analysis(r["id"])
    if a is None:
        raise RuntimeError("未解析の曲は直せません（先に解析してください）")
    try:
        bpm, downbeat, meter = float(bpm), float(downbeat), int(meter)
    except (TypeError, ValueError):
        raise ValueError("BPM と小節頭の時刻を数で指定してください")
    if not 40 <= bpm <= 260:
        raise ValueError("BPM は 40〜260 にしてください")
    if not 0 <= downbeat < a["duration"]:
        raise ValueError("小節頭の時刻が曲の外です")
    if meter not in (3, 4):
        raise ValueError("拍子は 3 か 4 です")
    # 自動の拍の判断材料も残す（倍・半分と小節頭の決め方を、直した拍から学ぶため: analysis/tempo_model.py）
    tp = a["tempo"]
    auto = {}
    if tp.get("source", "auto") == "auto":
        auto = {"auto_tempo": {k: tp.get(k) for k in ("bpm", "candidates", "feel")},
                "auto_phase_feats": a.get("downbeat_phase_feats")}
        beats = a.get("beats") or []
        if beats and abs(bpm / tp["bpm"] - 1) < 0.06 and meter == 4:
            import numpy as np
            b = np.asarray(beats)
            i = int(np.argmin(np.abs(b - downbeat)))
            if abs(b[i] - downbeat) < 0.3 * 60.0 / bpm:
                auto["true_phase"] = i % 4      # 直した小節頭は、自動の拍の 0〜3 番目のどれか
    else:
        old = load_tempo(r["id"], r["source_id"]) or {}
        auto = {k: old[k] for k in ("auto_tempo", "auto_phase_feats", "true_phase", "auto_bpm") if k in old}
    entry = {"track_id": r["id"], "title": r["title"], "source_id": r["source_id"], "bpm": round(bpm, 3),
             "downbeat": round(downbeat, 4), "meter": meter, "auto_bpm": a["tempo"]["bpm"],
             "auto_downbeat": a["bars"][0] if a.get("bars") else None,
             "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"), **auto}
    CHECK_DIR.mkdir(parents=True, exist_ok=True)
    _tempo_path(r["id"]).write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
    return entry


def delete_tempo(tid):
    p = _tempo_path(tid)
    if p.exists():
        p.unlink()
        return True
    return False


def all_tempos(con=None):
    """{track_id: 直した拍}（取り込み直した曲のものは除く）"""
    if not CHECK_DIR.exists():
        return {}
    con = con or connect()
    rows = {r["id"]: r for r in con.execute("SELECT id, source_id FROM tracks")}
    out = {}
    for p in CHECK_DIR.glob("*.tempo.json"):
        try:
            t = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        r = rows.get(t.get("track_id"))
        if r is not None and (r["source_id"] or "") == (t.get("source_id") or ""):
            out[r["id"]] = t
    return out
