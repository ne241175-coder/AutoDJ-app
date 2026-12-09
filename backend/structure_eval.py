"""構成解析の採点（正解 = シートの構成 ＋ 画面の「構成を確かめる」で人が直した構成）。

出す数字
  - 境界 F: 区切りが正解の ±3秒以内にあるか（適合率・再現率の調和平均）
  - サビ: 検出率（正解のサビ頭の ±3秒にサビの区間頭があった割合）・正しさ（サビと判定した区間が本当にサビだった割合）・F
  - サビが見つかった曲: 正解のサビと重なるサビ判定が1つ以上ある曲の割合
  - 同じ部分に同じラベル（ペア F）: 曲を 0.5 秒ごとに区切り、「正解で同じラベルの2点」が「自動でも同じグループ」か。
    同じ部分を同じと言えているか（再現率）と、違う部分を同じと言っていないか（適合率）の調和平均。
    落ちサビはサビと同じ部分として数える
  - 役割の一致: 0.5 秒ごとに、自動の役割（イントロ/A/B/サビ…）が正解と同じだった割合
"""
import numpy as np

from .evaluate import boundary_prf

TOL = 3.0
STEP = 0.5
SAME_PART = {"落ちサビ": "サビ"}


def truth_songs(con=None, need_bar_data=False):
    """[(track_id, title, analysis, 正解の区間（音源の時刻に補正済み）)]"""
    from .align import aligned_sections
    from .db import connect
    from .library import load_analysis
    from .sheet import load_cached
    con = con or connect()
    try:
        structure, _ = load_cached()
    except FileNotFoundError:
        return []
    out = []
    for name, s in structure.items():
        row = con.execute("SELECT id FROM tracks WHERE title=?", (name,)).fetchone()
        a = load_analysis(row["id"]) if row else None
        if a is None or not a.get("structure", {}).get("sections"):
            continue
        if need_bar_data and not a["structure"].get("bar_data"):
            continue
        secs, _ = aligned_sections(s, a)
        out.append((row["id"], name, a, secs))
    from . import collected                  # ほかの人が直して送ってくれた構成
    for key, title, a, s in collected.songs():
        if a["structure"].get("sections") and (a["structure"].get("bar_data") or not need_bar_data):
            out.append((key, title, a, [dict(x) for x in s["sections"]]))
    return out


def _frames(sections, times, key):
    out = [None] * len(times)
    for s in sections:
        end = s.get("end") if s.get("end") is not None else 1e9
        for i, t in enumerate(times):
            if s["start"] <= t < end:
                out[i] = key(s)
    return out


def pairwise_f(ref, est):
    """ref / est: 時刻ごとのラベル（None は数えない）。戻り値 (P, R, F)"""
    idx = [i for i in range(len(ref)) if ref[i] is not None and est[i] is not None]
    if len(idx) < 2:
        return 0.0, 0.0, 0.0
    r = np.array([ref[i] for i in idx], dtype=object)
    e = np.array([est[i] for i in idx], dtype=object)
    R = r[:, None] == r[None, :]
    E = e[:, None] == e[None, :]
    iu = np.triu_indices(len(idx), 1)
    R, E = R[iu], E[iu]
    both = float((R & E).sum())
    p = both / max(1.0, float(E.sum()))
    rc = both / max(1.0, float(R.sum()))
    return p, rc, (2 * p * rc / (p + rc) if p + rc else 0.0)


def song_scores(truth, est):
    """1曲分の点数。truth: 正解の区間, est: 自動の区間（role, group, start, end）"""
    end = max([t.get("end") or t["start"] for t in truth] + [s["end"] for s in est])
    times = np.arange(0, end, STEP)
    ref_b = [t["start"] for t in truth][1:]
    est_b = [s["start"] for s in est][1:]
    bp, br, bf = boundary_prf(est_b, ref_b, tol=TOL)
    ref_lab = _frames(truth, times, lambda s: SAME_PART.get(s["label"], s["label"]))
    est_grp = _frames(est, times, lambda s: s.get("group"))
    pp, pr, pf = pairwise_f(ref_lab, est_grp)
    ref_role = _frames(truth, times, lambda s: s["role"])
    est_role = _frames(est, times, lambda s: s["role"])
    pairs = [(a, b) for a, b in zip(ref_role, est_role) if a is not None and b is not None and a != "other"]
    fam = {"chorus_drop": "chorus"}
    role_acc = float(np.mean([a == b for a, b in pairs])) if pairs else float("nan")
    role_fam = float(np.mean([fam.get(a, a) == fam.get(b, b) for a, b in pairs])) if pairs else float("nan")
    # サビ
    ch_ranges = [(t["start"], t.get("end") or 1e9) for t in truth if t["role"] in ("chorus", "chorus_drop")]
    ref_ch = [t["start"] for t in truth if t["role"] == "chorus"]
    est_ch = np.array([s["start"] for s in est if s["role"] in ("chorus", "chorus_drop")])
    hit = [len(est_ch) > 0 and float(np.min(np.abs(est_ch - t))) <= TOL for t in ref_ch]

    def overlap_ok(s):
        xs = np.linspace(s["start"], s["end"], 8)
        return np.mean([any(a - 1.5 <= x < b - 1.5 for a, b in ch_ranges) for x in xs]) > 0.5
    flagged = [s for s in est if s["role"] in ("chorus", "chorus_drop")]
    correct = [overlap_ok(s) for s in flagged]
    # サビの「時間」で見た一致: 正解のサビのうち自動でもサビの割合（網羅率）、自動のサビのうち本当にサビの割合
    is_ref_ch = [r in ("chorus", "chorus_drop") if r else None for r in ref_role]
    is_est_ch = [r in ("chorus", "chorus_drop") if r else None for r in est_role]
    both = [(a, b) for a, b in zip(is_ref_ch, is_est_ch) if a is not None and b is not None]
    ref_t = sum(1 for a, b in both if a)
    est_t = sum(1 for a, b in both if b)
    hit_t = sum(1 for a, b in both if a and b)
    # 正解のサビ（1回ずつ）が、半分以上サビと付いたか → 全部の回がそうなら「サビが全部そろった」
    occ = []
    for t in truth:
        if t["role"] != "chorus":
            continue
        idx = [i for i, x in enumerate(times) if t["start"] <= x < (t.get("end") or 1e9) and is_est_ch[i] is not None]
        if idx:
            occ.append(np.mean([is_est_ch[i] for i in idx]) >= 0.5)
    return {"boundary_f": bf, "boundary_p": bp, "boundary_r": br,
            "pair_f": pf, "pair_p": pp, "pair_r": pr, "role_acc": role_acc, "role_acc_family": role_fam,
            "chorus_recall": float(np.mean(hit)) if hit else float("nan"),
            "chorus_precision": float(np.mean(correct)) if correct else float("nan"),
            "chorus_found": bool(any(correct)) if ref_ch else None,
            "chorus_cover": hit_t / ref_t if ref_t else float("nan"),
            "chorus_time_precision": hit_t / est_t if est_t else float("nan"),
            "chorus_all": bool(all(occ)) if occ else None,
            "chorus_occ_rate": float(np.mean(occ)) if occ else float("nan"),
            "n_auto": len(est), "n_truth": len(truth)}


def summarize(rows):
    def m(k):
        v = [r[k] for r in rows if r.get(k) is not None and not (isinstance(r[k], float) and np.isnan(r[k]))]
        return float(np.mean(v)) if v else float("nan")
    rec, prec = m("chorus_recall"), m("chorus_precision")
    found = [r["chorus_found"] for r in rows if r.get("chorus_found") is not None]
    allc = [r["chorus_all"] for r in rows if r.get("chorus_all") is not None]
    return {"songs": len(rows), "boundary_f": m("boundary_f"), "pair_f": m("pair_f"), "pair_p": m("pair_p"),
            "pair_r": m("pair_r"), "role_acc": m("role_acc"), "role_acc_family": m("role_acc_family"),
            "chorus_recall": rec, "chorus_precision": prec,
            "chorus_f": 2 * rec * prec / (rec + prec) if rec + prec else 0.0,
            "chorus_found": float(np.mean(found)) if found else float("nan"),
            "chorus_cover": m("chorus_cover"), "chorus_time_precision": m("chorus_time_precision"),
            "chorus_occ_rate": m("chorus_occ_rate"), "chorus_all": float(np.mean(allc)) if allc else float("nan")}


def format_summary(s, title=""):
    return (f"{title}{s['songs']}曲  境界F {s['boundary_f']:.2f} / サビ 検出率 {s['chorus_recall']:.2f}・正しさ "
            f"{s['chorus_precision']:.2f}（F {s['chorus_f']:.2f}）・サビが見つかった曲 {s['chorus_found']:.0%} / "
            f"同じ部分に同じラベル（ペアF）{s['pair_f']:.2f} / 役割の一致 {s['role_acc']:.0%} / "
            f"サビの回のうちサビと付いた割合 {s['chorus_occ_rate']:.0%}・全部の回がそろった曲 {s['chorus_all']:.0%}・"
            f"サビと付けた時間の正しさ {s['chorus_time_precision']:.0%}")


def truth_roles(est, truth):
    """自動の区間ごとに、いちばん長く重なる正解の役割（重なりが半分未満・「その他」なら None）"""
    out = []
    for s in est:
        best, cover = None, 0.0
        for t in truth:
            end = t.get("end") if t.get("end") is not None else 1e9
            ov = min(s["end"], end) - max(s["start"], t["start"])
            if ov > cover:
                best, cover = t["role"], ov
        dur = max(1e-6, s["end"] - s["start"])
        out.append(best if best and best != "other" and cover >= 0.5 * dur else None)
    return out
