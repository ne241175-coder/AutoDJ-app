"""正解データから「区切り確率」モデルを学習する（教師あり学習）。

正解の出どころ
- スプレッドシートの「構成入力」（sheet-sync で取り込んだもの）
- truth.json（evaluate と同じ形式: [{"track_id": 1, "sections": [開始秒, ...]}]）

やること
1. 解析済みの各曲について、小節ごとの特徴量（analysis の bar_features）と正解ラベル
   （その小節が正解の区間頭に一番近い小節なら 1）を作る
2. 1曲ずつ外して学習→外した曲で採点（leave-one-song-out）し、今のルールより良いかを数字で出す
   ・しきい値は、この答え合わせで一番 F 値が良くなるものを自動で選ぶ
   ・採った境界が実際に正解だった割合から「信頼度」の換算表を作る（確率 0.3 → 信頼度 0.5 など）
3. 全曲で学習したモデルを data/model/boundary.json に保存（ルールより悪ければ enabled=false で保存）
正解を足すたびに `python -m backend.cli learn` を実行し直せば、そのぶん賢くなる
（画面の「構成を確かめる」で保存したときは、裏で自動的に学び直す: backend/relearn.py）。
v0.5: 解析結果に小節ごとの特徴量が残るので、学び直したら全曲の構成を音源を読まずに付け直す（relabel_all）。
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .analysis.boundary_model import CONTEXT, FEATURE_NAMES, MODEL_PATH, pick_boundaries, with_context
from .db import connect
from .evaluate import boundary_prf
from .library import load_analysis

TOL = 3.0  # 境界の一致とみなす許容（秒）


def collect_truth(con=None, truth_json=None):
    """{track_id: [正解の区間頭（秒）...]}  0秒付近の曲頭は除く"""
    con = con or connect()
    out = {}
    try:
        from .sheet import load_cached
        structure, _ = load_cached()
    except FileNotFoundError:
        structure = {}
    from .align import aligned_sections
    for name, s in structure.items():
        row = con.execute("SELECT id FROM tracks WHERE title=?", (name,)).fetchone()
        a = load_analysis(row["id"]) if row else None
        if a is not None:
            secs, _ = aligned_sections(s, a)   # 計測した動画と音源のズレを補正
            out[row["id"]] = [x["start"] for x in secs]
    if truth_json and Path(truth_json).exists():
        for t in json.loads(Path(truth_json).read_text(encoding="utf-8")):
            if t.get("sections"):
                out[int(t["track_id"])] = list(t["sections"])
    return {k: sorted(t for t in v if t > 1.0) for k, v in out.items()}


def song_example(analysis, truth_times):
    st = analysis["structure"]
    F = np.asarray(st.get("bar_features") or [], float)
    bars = np.asarray(analysis["bars"][:len(F)], float)
    if len(F) < 8 or F.shape[1] != len(FEATURE_NAMES):   # 古い解析（特徴量が足りない）は使わない
        return None
    y = np.zeros(len(F))
    for t in truth_times:
        i = int(np.argmin(np.abs(bars - t)))
        if abs(bars[i] - t) <= TOL:
            y[i] = 1
    return {"X": F, "y": y, "bars": bars, "truth": truth_times,
            "rule_bounds": st.get("rule_bounds") or [s["start_bar"] for s in st["sections"]] + [len(F)]}


def build_dataset(pairs):
    """pairs: [(track_id, analysis, truth_times)]"""
    data = []
    for tid, a, truth in pairs:
        ex = song_example(a, truth)
        if ex is not None and ex["y"].sum() > 0:
            ex["track_id"] = tid
            data.append(ex)
    return data


def _cols(X, cols):
    return X if cols is None else X[:, cols]


def _train_rows(d, cols=None):
    """前後の小節も並べた特徴量と正解。正解の隣の小節は「区切りではない」と教えない
    （シートの秒数は ±1 小節ずれることが多いので、隣を不正解にすると学習が混乱する）"""
    X, y = with_context(_cols(d["X"], cols), CONTEXT), d["y"]
    keep = np.ones(len(y), bool)
    for i in np.where(y == 1)[0]:
        for dd in (-1, 1):
            if 0 <= i + dd < len(y) and y[i + dd] == 0:
                keep[i + dd] = False
    return X[keep], y[keep]


def _fit(data, C=0.3, cols=None):
    from sklearn.linear_model import LogisticRegression
    rows = [_train_rows(d, cols) for d in data]
    X, y = np.vstack([r[0] for r in rows]), np.concatenate([r[1] for r in rows])
    mean, std = X.mean(0), X.std(0) + 1e-9
    clf = LogisticRegression(C=C, max_iter=4000)
    clf.fit((X - mean) / std, y)
    out = {"coef": clf.coef_[0].tolist(), "intercept": float(clf.intercept_[0]),
           "mean": mean.tolist(), "std": std.tolist(), "context": CONTEXT}
    if cols is not None:
        out["columns"] = [int(c) for c in cols]
    return out


def _prob(m, X):
    Z = (with_context(_cols(X, m.get("columns")), m["context"]) - np.array(m["mean"])) / np.array(m["std"])
    return 1 / (1 + np.exp(-(Z @ np.array(m["coef"]) + m["intercept"])))


def _f(bars, idx, truth):
    est = [float(bars[i]) for i in idx[1:-1] if i < len(bars)]
    return boundary_prf(est, truth, tol=TOL)[2]


THRESHOLDS = (0.05, 0.08, 0.1, 0.12, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.75)


def cross_validate(data, threshold=None, cols=None):
    """1曲ずつ外して学習→その曲で採点。threshold=None なら一番良いしきい値を選ぶ。
    戻り値: dict(model_f, rule_f, per_song, f_by_threshold, best_threshold, threshold, calibration)"""
    probs = []
    for k, ex in enumerate(data):
        m = _fit([d for j, d in enumerate(data) if j != k], cols=cols)
        probs.append(_prob(m, ex["X"]))
    by_thr = {t: float(np.mean([_f(ex["bars"], pick_boundaries(p, t), ex["truth"]) for ex, p in zip(data, probs)]))
              for t in THRESHOLDS}
    best = max(by_thr, key=by_thr.get)
    thr = best if threshold is None else threshold
    per = [{"track_id": ex["track_id"],
            "model_f": _f(ex["bars"], pick_boundaries(p, thr), ex["truth"]),
            "rule_f": _f(ex["bars"], ex["rule_bounds"], ex["truth"])} for ex, p in zip(data, probs)]
    return {"model_f": float(np.mean([r["model_f"] for r in per])),
            "rule_f": float(np.mean([r["rule_f"] for r in per])),
            "per_song": per, "f_by_threshold": by_thr, "best_threshold": best, "threshold": thr,
            "calibration": _calibrate(data, probs, thr), "columns": cols}


def _calibrate(data, probs, thr):
    """採った境界の確率 → 実際に正解（±TOL秒）だった割合、の換算表（単調増加）"""
    from sklearn.isotonic import IsotonicRegression
    raw, hit = [], []
    for ex, p in zip(data, probs):
        truth = np.asarray(ex["truth"], float)
        for i in pick_boundaries(p, thr)[1:-1]:
            raw.append(float(p[i]))
            hit.append(float(len(truth) > 0 and np.min(np.abs(truth - ex["bars"][i])) <= TOL))
    if len(raw) < 10:
        return None
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(raw, hit)
    xs = np.linspace(0, 1, 41)
    return {"x": xs.round(3).tolist(), "y": np.round(iso.predict(xs), 3).tolist(),
            "precision": round(float(np.mean(hit)), 3)}


# 区切りでは使わないことがある特徴量（v0.5 のドラムの手がかり。サビ・役割の判定には使う）。
# 使う・使わないの両方を 1曲ずつ外して採点し、良い方を選ぶ
OPTIONAL_BOUNDARY_FEATURES = ("kick_dens", "snare_dens", "hat_dens", "crash_head", "perc_lvl", "st_perc", "loud_lvl")


def best_cross_validate(data, threshold=None, log=print):
    cands = {"全部": None,
             "ドラムの手がかりなし": [i for i, n in enumerate(FEATURE_NAMES) if n not in OPTIONAL_BOUNDARY_FEATURES]}
    res = {k: cross_validate(data, threshold, cols=c) for k, c in cands.items()}
    best = max(res, key=lambda k: res[k]["model_f"])
    log("区切りの特徴量の組み合わせ: " + "  ".join(f"{k}→F {v['model_f']:.3f}" for k, v in res.items()) + f" → {best}")
    return res[best]


def train_and_save(data, threshold=None, path=MODEL_PATH, cv=None, min_confidence=0.0):
    cv = cv or cross_validate(data, threshold)
    m = _fit(data, cols=cv.get("columns"))
    m.update({
        "feature_names": FEATURE_NAMES, "threshold": cv["threshold"], "min_confidence": min_confidence,
        "calibration": cv["calibration"],
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "n_songs": len(data), "n_boundaries": int(sum(d["y"].sum() for d in data)),
        "cv_model_f": round(cv["model_f"], 3), "cv_rule_f": round(cv["rule_f"], 3),
        # ルールより良いときだけ解析で使う
        "enabled": cv["model_f"] >= cv["rule_f"],
    })
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return m, cv


def learn(truth_json=None, threshold=None, min_confidence=0.0, con=None, log=print, reason="コマンド"):
    con = con or connect()
    truth = collect_truth(con, truth_json)
    pairs = []
    for tid, times in truth.items():
        a = load_analysis(tid)
        if a is None or not a["structure"].get("bar_features"):
            continue
        pairs.append((tid, a, times))
    from . import collected                  # ほかの人が直して送ってくれた構成（開発者が contribute-pull したもの）
    for key, _, a, s in collected.songs():
        if a["structure"].get("bar_features"):
            pairs.append((key, a, sorted(x["start"] for x in s["sections"] if x["start"] > 1.0)))
    data = build_dataset(pairs)
    if len(data) < 3:
        raise RuntimeError(f"学習に使える曲が {len(data)} 曲しかありません（正解があり、v0.3 以降で解析済みの曲が3曲以上必要）。"
                           "analyze --set sheet -f を実行してください")
    cv = best_cross_validate(data, threshold, log=log)
    m, _ = train_and_save(data, threshold, cv=cv, min_confidence=min_confidence)
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM tracks")}
    for r in cv["per_song"]:
        mark = "↑" if r["model_f"] > r["rule_f"] + 0.01 else ("↓" if r["model_f"] < r["rule_f"] - 0.01 else "＝")
        log(f"  {titles.get(r['track_id'], r['track_id'])}: ルール F={r['rule_f']:.2f} → 学習 F={r['model_f']:.2f} {mark}")
    log(f"--- {len(data)}曲・境界{m['n_boundaries']}個で学習（1曲ずつ外して採点、許容±{TOL:.0f}秒）")
    log(f"境界F値: ルール {cv['rule_f']:.2f} → 学習モデル {cv['model_f']:.2f}（しきい値 {cv['threshold']:.2f}）")
    log("しきい値ごとの F: " + "  ".join(f"{t:.2f}→{v:.2f}" for t, v in cv["f_by_threshold"].items()))
    cal = cv["calibration"]
    if cal:
        def c(p):
            return float(np.interp(p, cal["x"], cal["y"]))
        log(f"採った境界のうち正解だった割合 {cal['precision']:.0%}。"
            f"信頼度の目安: 確率0.2→{c(0.2):.0%} / 0.4→{c(0.4):.0%} / 0.6→{c(0.6):.0%}")
    if min_confidence > 0:
        log(f"信頼度 {min_confidence:.0%} 未満の境界は採りません（--min-confidence）")
    if m["enabled"]:
        log(f"→ 学習モデルを使います（{MODEL_PATH}）。このあと全曲の構成を付け直します（音源は読みません）")
    else:
        log("→ まだルールの方が良いので、学習モデルは使いません（正解を増やして再実行してください）")
    # 音源分離なし用の区切りモデル（分離の特徴量を 0 にして学習）
    from .analysis.extra_features import EXTRA_NAMES, STEM_NAMES
    from .analysis.boundary_model import BASE_NAMES
    from .config import variant_path
    sc = [len(BASE_NAMES) + EXTRA_NAMES.index(k) for k in STEM_NAMES]
    ns = []
    for d in data:
        X = d["X"].copy()
        X[:, sc] = 0.0
        ns.append({**d, "X": X})
    cv_ns = best_cross_validate(ns, threshold, log=lambda *a: None)
    train_and_save(ns, threshold, path=variant_path(MODEL_PATH, "nostem"), cv=cv_ns, min_confidence=min_confidence)
    log(f"音源分離なし用の区切りモデル: 1曲ずつ外した F {cv_ns['model_f']:.2f}")
    learn_chorus(con, log=log, apply_all=False, variant="nostem")
    lm = learn_chorus(con, log=log)
    learn_tempo(con, log=log)
    record_history(m, lm, reason=reason)
    return m, cv


HISTORY_PATH = MODEL_PATH.parent / "history.jsonl"


def record_history(boundary_model, label_model, reason=""):
    """学び直すたびの採点（1曲ずつ外した採点）を data/model/history.jsonl に足していく（画面の「学習の記録」）"""
    lcv = (label_model or {}).get("cv") or {}
    from .analysis import role_model
    rm = role_model.load_model()
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reason": reason,
             "n_songs": (label_model or {}).get("n_songs") or (boundary_model or {}).get("n_songs"),
             "boundary_f": (boundary_model or {}).get("cv_model_f"),
             "chorus_occ_rate": lcv.get("chorus_occ_rate"), "chorus_all": lcv.get("chorus_all"),
             "chorus_time_precision": lcv.get("chorus_time_precision"),
             "role_acc": ((rm or {}).get("cv") or {}).get("role_acc", lcv.get("role_acc")),
             "pair_f": lcv.get("pair_f")}
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def load_history():
    if not HISTORY_PATH.exists():
        return []
    out = []
    for line in HISTORY_PATH.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def learn_tempo(con=None, log=print):
    """画面で直した拍から、BPM の倍・半分と小節頭の決め方を学ぶ（analysis/tempo_model.py）"""
    from .analysis import tempo_model
    from .checks import all_tempos
    from . import collected
    tempos = list(all_tempos(con).values()) + collected.tempos()
    if not tempos:
        return None
    return tempo_model.learn(tempos, log=log)


# ---------- サビの判定 ----------
CHORUS_THRESHOLDS = (0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6)


def collect_chorus_truth(con=None):
    """[(track_id, analysis, 正解の区間（ズレ補正済み）)]  シートの構成があり、chorus_features 付きで解析済みの曲"""
    con = con or connect()
    from .align import aligned_sections
    from .sheet import load_cached
    try:
        structure, _ = load_cached()
    except FileNotFoundError:
        return []
    out = []
    for name, s in structure.items():
        row = con.execute("SELECT id FROM tracks WHERE title=?", (name,)).fetchone()
        a = load_analysis(row["id"]) if row else None
        if a is None:
            continue
        st = a["structure"]
        if not st.get("sections") or len(st.get("chorus_features") or []) != len(st["sections"]):
            continue
        secs, _ = aligned_sections(s, a)
        out.append((row["id"], a, secs))
    from . import collected
    for key, _, a, s in collected.songs():
        st = a["structure"]
        if st.get("sections") and len(st.get("chorus_features") or []) == len(st["sections"]):
            out.append((key, a, [dict(x) for x in s["sections"]]))
    return out


def chorus_labels(sections, truth):
    """自動の区間ごとに、正解のサビと半分以上重なっていれば 1"""
    ranges = [(t["start"] - 1.5, (t.get("end") or 1e9) - 1.5) for t in truth if t["role"] == "chorus"]

    def inside(x):
        return any(a <= x < b for a, b in ranges)
    return np.array([float(np.mean([inside(x) for x in np.linspace(s["start"], s["end"], 8)]) > 0.5)
                     for s in sections])


def chorus_score(items, flags):
    """items: [(sections, truth, labels)], flags: 区間ごとの「サビと判定したか」。
    戻り値: (検出率R = 正解のサビ頭のうち ±TOL 秒にサビ判定の区間頭があった割合,
             正しさP = サビと判定した区間のうち本当にサビだった割合, F)"""
    rec, prec = [], []
    for (secs, truth, lab), fl in zip(items, flags):
        fl = np.asarray(fl, bool)
        est = np.array([s["start"] for s, c in zip(secs, fl) if c])
        ref = [t["start"] for t in truth if t["role"] == "chorus"]
        if ref:
            rec.append(np.mean([len(est) > 0 and np.min(np.abs(est - t)) <= TOL for t in ref]))
        if fl.any():
            prec.append(lab[fl].mean())
    r, p = (float(np.mean(rec)) if rec else 0.0), (float(np.mean(prec)) if prec else 0.0)
    return r, p, (2 * r * p / (r + p) if r + p else 0.0)


GROUP_THRESHOLDS = (0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8)
ROLE_CHORUS_THRESHOLDS = (0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6)


def _objective(summary):
    """サビの見つけやすさ（どの曲でも見つかる・何回あっても全部サビ・サビでない所をサビにしない）を一番に、
    同じ部分に同じラベル・役割の一致も見る"""
    g = lambda k: 0.0 if summary[k] != summary[k] else summary[k]      # noqa: E731  NaN → 0
    return (g("chorus_f") + 0.5 * g("chorus_found") + 0.5 * g("chorus_all") + 0.8 * g("chorus_time_precision")
            + 0.3 * g("pair_f") + 0.3 * g("role_acc"))


def learn_chorus(con=None, log=print, path=None, apply_all=True, variant=""):
    """構成のラベル付け（グループ分け・サビ・役割）を正解（シート＋確かめた構成）に合わせて学ぶ。
    1. 同じ部分をまとめるしきい値: 正解で同じラベルの所が同じグループになるよう選ぶ
    2. サビの確率（ロジスティック回帰）: 1曲ずつ外して学習→外した曲で採点し、サビと決めるしきい値も選ぶ
    3. ルール（学習なし）より良ければ保存し、解析済みの全曲の構造を付け直す（音源は読まない）"""
    import copy
    from .analysis import chorus_model as cm
    from .analysis import labels as lb
    from .analysis.boundary_model import FEATURE_NAMES as FN
    from .analysis.structure import restructure
    from . import structure_eval as se
    con = con or connect()
    songs = se.truth_songs(con, need_bar_data=True)
    if len(songs) < 5:
        log(f"構成のラベルの学習: 使える曲が {len(songs)} 曲しかありません（analyze --all -f で解析し直すと増えます）")
        return None
    # variant="nostem": 音源分離の特徴量を消して学習（分離を入れていない環境・分離していない曲で使うモデル）
    drop = {"drop_stems": True} if variant == "nostem" else {}
    if variant:
        log(f"=== 音源分離なし用（{variant}）===")
    # 1. グループ分けのしきい値
    by_g = {}
    rule_st = {}
    for sim in lb.SIMILARITIES:
        for g in GROUP_THRESHOLDS:
            rows = []
            for tid, _, a, truth in songs:
                st = restructure(a, {"chorus": None, "roles": None, "group_threshold": g, "similarity": sim, **drop})
                rule_st[(tid, sim, g)] = st
                rows.append(se.song_scores(truth, st["sections"]))
            by_g[(sim, g)] = se.summarize(rows)
    sim_best, g_best = max(by_g, key=lambda x: by_g[x]["pair_f"])
    rule = by_g[(sim_best, g_best)]
    # 同じ部分の回どうしで区切りをそろえる補正: 使う・使わないを比べる（区切りの F とペア F）
    al_rows, al_st = [], {}
    for tid, _, a, truth in songs:
        st = restructure(a, {"chorus": None, "roles": None, "group_threshold": g_best, "similarity": sim_best,
                             "align_repeats": True, **drop})
        al_st[tid] = st
        al_rows.append(se.song_scores(truth, st["sections"]))
    al = se.summarize(al_rows)
    align = al["boundary_f"] + al["pair_f"] > rule["boundary_f"] + rule["pair_f"] + 0.005
    log(f"同じ部分の回どうしで区切りをそろえる補正: なし 区切りF {rule['boundary_f']:.3f}・ペアF {rule['pair_f']:.3f} / "
        f"あり {al['boundary_f']:.3f}・{al['pair_f']:.3f} → {'使う' if align else '使わない'}")
    if align:
        rule = al
        for tid, _, a, truth in songs:
            rule_st[(tid, sim_best, g_best)] = al_st[tid]
    # 2. サビの確率
    base = [(tid, truth, rule_st[(tid, sim_best, g_best)], np.asarray(a["structure"]["bar_features"], float))
            for tid, _, a, truth in songs]
    X = [np.asarray(st["chorus_features"], float) for _, _, st, _ in base]
    Y = [chorus_labels(st["sections"], truth) for _, truth, st, _ in base]
    probs = []
    for k in range(len(base)):
        m = cm.fit(np.vstack([x for j, x in enumerate(X) if j != k]), np.concatenate([y for j, y in enumerate(Y) if j != k]))
        probs.append(cm.predict(m, X[k]))

    def with_probs(t):
        rows = []
        for (tid, truth, st, F), p in zip(base, probs):
            secs = copy.deepcopy(st["sections"])
            lb.assign_roles(secs, p, F, FN, chorus_threshold=t)
            rows.append(se.song_scores(truth, secs))
        return se.summarize(rows)
    by_t = {t: with_probs(t) for t in ROLE_CHORUS_THRESHOLDS}
    t_best = max(by_t, key=lambda t: _objective(by_t[t]))
    log("サビのしきい値ごと（サビの回のうちサビ / 全部の回がそろった曲 / サビと付けた時間の正しさ）: " + "  ".join(
        f"{t:.2f}→{v['chorus_occ_rate']:.0%}/{v['chorus_all']:.0%}/{v['chorus_time_precision']:.0%}" for t, v in by_t.items()))
    cv = by_t[t_best]
    model = cm.fit(np.vstack(X), np.concatenate(Y))
    enabled = _objective(cv) >= _objective(rule)
    # 3. 役割のモデル（サビの確率は 1曲ずつ外したもの を使う）
    role_info = _learn_roles(base, probs, t_best, log)
    if role_info and _objective(role_info["cv"]) > _objective(cv if enabled else rule):
        role_info["model"]["enabled"] = True
    elif role_info:
        role_info["model"]["enabled"] = False
    model.update({"threshold": t_best, "n_songs": len(songs),
                  "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "cv": {k: round(v, 3) for k, v in cv.items() if isinstance(v, float)},
                  "rule": {k: round(v, 3) for k, v in rule.items() if isinstance(v, float)},
                  "enabled": enabled})
    from .config import variant_path
    out = Path(path or variant_path(cm.MODEL_PATH, variant))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    cm.LABEL_PARAMS_PATH.parent.mkdir(parents=True, exist_ok=True)
    variant_path(cm.LABEL_PARAMS_PATH, variant).write_text(json.dumps({
        "group_threshold": g_best, "similarity": sim_best, "align_repeats": align, "trained_at": model["trained_at"], "n_songs": len(songs),
        "pair_f_by_threshold": {f"{k[0]}:{k[1]}": round(v["pair_f"], 3) for k, v in by_g.items()}},
        ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"--- 構成のラベル（{len(songs)}曲。サビの判定は1曲ずつ外して学習→外した曲で採点）")
    sim_ja = {"base": "小節平均", "seq": "拍ごとの根音・メロディ", "vocal": "分離した歌・ベース"}
    for sim in lb.SIMILARITIES:
        log(f"同じ部分のまとめ方（{sim_ja[sim]}）しきい値ごとのペアF: " + "  ".join(
            f"{g:.2f}→{v['pair_f']:.2f}" for (sm, g), v in by_g.items() if sm == sim))
    log(f"→ {sim_ja[sim_best]}・しきい値 {g_best:.2f}")
    log(se.format_summary(rule, "ルール:           "))
    log(se.format_summary(cv, "サビの学習モデル: ") + f"（サビのしきい値 {t_best:.2f}）")
    if role_info:
        log(se.format_summary(role_info["cv"], "役割の学習モデル: ")
            + f"（サビは{'サビの判定' if role_info['model']['chorus_from'] == 'chorus_model' else '役割のモデル'}で・同じ部分のそろえ方 {role_info['model']['share']}）")
        rm_path = variant_path(role_info["path"], variant)
        role_info["path"] = rm_path
        rm_path.parent.mkdir(parents=True, exist_ok=True)
        rm_path.write_text(json.dumps(role_info["model"], ensure_ascii=False, indent=1), encoding="utf-8")
    if role_info and role_info["model"]["enabled"]:
        log(f"→ 役割の学習モデルを使います（{role_info['path']}）")
    elif enabled:
        log(f"→ サビの学習モデル＋音楽の型のルールを使います（{out}）")
    else:
        log("→ まだルールの方が良いので、学習モデルは使いません")
    if apply_all:
        n = relabel_all(con)
        log(f"解析済みの {n} 曲の構成（区切り・グループ・ラベル）を付け直しました")
    return model


learn_structure = learn_chorus

ROLE_SHARES = (0.0, 0.5, 1.0, 1.5)


def _learn_roles(base, probs, chorus_threshold=0.5, log=print):
    """役割のモデルを 1曲ずつ外して学習→採点。戻り値: {"model", "cv", "path"}（学習できなければ None）"""
    import copy
    from .analysis import role_model as rm
    from .analysis.boundary_model import FEATURE_NAMES as FN
    from . import structure_eval as se
    RX, RY = [], []
    for (tid, truth, st, F), p in zip(base, probs):
        RX.append(rm.features(st["sections"], p, F, FN))
        RY.append(se.truth_roles(st["sections"], truth))
    if sum(r is not None for y in RY for r in y) < 30:
        return None

    def rows_of(idx):
        X = np.vstack([RX[j][[i for i, r in enumerate(RY[j]) if r]] for j in idx])
        y = [r for j in idx for r in RY[j] if r]
        return X, y
    Ps = []
    for k in range(len(base)):
        X, y = rows_of([j for j in range(len(base)) if j != k])
        Ps.append(rm.predict(rm.fit(X, y), RX[k]))
    from .analysis import labels as lb
    # サビはサビの判定（グループ単位・必ず1つ）で決める場合の、決まったサビ
    fixed_all = []
    for (tid, truth, st, F), p in zip(base, probs):
        groups = {}
        for i, s_ in enumerate(st["sections"]):
            groups.setdefault(s_["gid"], []).append(i)
        loud, perc = lb._levels(st["sections"], F, FN)
        fixed_all.append(lb.chorus_roles(st["sections"], np.asarray(p, float), groups, loud, perc,
                                         np.array([s_["energy"] for s_ in st["sections"]]), chorus_threshold)[0])
    by_opt = {}
    for src in ("chorus_model", "role_model"):
        for sh in ROLE_SHARES:
            rows = []
            for (tid, truth, st, F), P, fx in zip(base, Ps, fixed_all):
                secs = copy.deepcopy(st["sections"])
                for s_, r in zip(secs, rm.decide(secs, P, share=sh, fixed=fx if src == "chorus_model" else None)):
                    s_["role"] = r
                rows.append(se.song_scores(truth, secs))
            by_opt[(src, sh)] = se.summarize(rows)
    src, sh = max(by_opt, key=lambda x: _objective(by_opt[x]))
    X, y = rows_of(range(len(base)))
    model = rm.fit(X, y)
    model.update({"share": sh, "chorus_from": src, "n_songs": len(base), "n_sections": len(y),
                  "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "cv": {k: round(v, 3) for k, v in by_opt[(src, sh)].items() if isinstance(v, float)}})
    return {"model": model, "cv": by_opt[(src, sh)], "path": rm.MODEL_PATH}


def relabel_all(con=None, model=None):
    """解析済みの全曲の構造を、いまのモデル（区切り・サビ・グループ分け）で付け直す（音源は読まない）。
    戻り値: 付け直した曲数（小節ごとの特徴量が残っていない古い解析は飛ばす）"""
    from .analysis.structure import restructure
    from .library import analysis_path
    con = con or connect()
    n = 0
    for r in con.execute("SELECT id FROM tracks WHERE analyzed_at IS NOT NULL"):
        a = load_analysis(r["id"])
        if a is None:
            continue
        st = restructure(a)
        if st is None:
            continue
        a["structure"] = st
        analysis_path(r["id"]).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
        n += 1
    return n
