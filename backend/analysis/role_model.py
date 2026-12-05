"""区間の役割（イントロ / A / B / サビ / 落ちサビ / Cメロ / 間奏 / アウトロ）を当てる学習モデル。

ルール（labels.assign_roles）は「イントロのあと最初のグループが A」「サビの直前が B」のような決め打ちで、
外れる曲が多かった（シート49曲で役割の一致 50% 前後）。ここでは区間ごとに
  - 位置（曲のどのあたりか・最初/最後か）、長さ、音量・ドラム・歌の大きさ（曲の中での相対値）
  - サビの確率（chorus_model）と、前後の区間のサビの確率（サビの前は B、サビのあとは A や間奏になりやすい）
  - 同じグループの数・何回目の登場か・グループの平均のサビの確率
  - 最初のサビより前か後か、2回目のサビより後か（Cメロは後半に出る）
を並べ、人が付けた役割（シート・確かめた構成）を正解にした多クラスのロジスティック回帰で確率を出す。
最後に同じグループの区間どうしで確率を持ち寄って役割をそろえ（同じ部分に同じラベル）、サビが1つも無ければ
サビの確率が一番高いグループをサビにする。
"""
import json
from pathlib import Path

import numpy as np

from ..config import DATA_DIR

ROLES = ["intro", "verse", "prechorus", "chorus", "chorus_drop", "bridge", "interlude", "outro"]
MODEL_PATH = DATA_DIR / "model" / "roles.json"
DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "default_role_model.json"
VERSION = 2
SHARED = {"verse", "prechorus", "chorus", "bridge"}   # 同じグループならそろえる役割
LEVELS = ["vocal_lvl", "loud_lvl", "perc_lvl", "kick_dens", "hat_dens", "snare_dens", "rms_lvl", "crash_head",
          "voc_lvl_s", "voc_pitch", "drum_s"]      # 後ろ3つは音源分離があるとき（歌の大きさ・高さ・ドラム）


def features(sections, chorus_prob, F=None, names=()):
    """区間ごとの特徴量 (区間数 x 次元)。sections には gid（グループ番号）が付いている前提"""
    k = len(sections)
    p = np.asarray(chorus_prob, float)
    F = np.asarray(F, float) if F is not None and len(F) else None
    gid = [s["gid"] for s in sections]
    groups = {}
    for i, g in enumerate(gid):
        groups.setdefault(g, []).append(i)
    n_bars = max(1, sections[-1]["end_bar"])

    def lv(name):
        if F is None or name not in names:
            return np.zeros(k)
        c = list(names).index(name)
        v = np.array([F[s["start_bar"]:max(s["start_bar"] + 1, s["end_bar"]), c].mean() for s in sections])
        return (v - v.mean()) / (v.std() + 1e-9)
    L = np.stack([lv(n) for n in LEVELS], 1)
    e = np.array([s["energy"] for s in sections])
    ez = (e - e.mean()) / (e.std() + 1e-9)
    order = np.argsort(-p)
    hi = set(order[:max(1, k // 4)].tolist())            # サビらしい上位の区間
    first_hi = min(hi)
    second_hi = sorted(hi)[1] if len(hi) >= 2 else k
    rows = []
    for i, s in enumerate(sections):
        g = groups[gid[i]]
        occ = g.index(i)
        gp = float(np.mean(p[g]))
        rows.append(np.concatenate([[
            s["start_bar"] / n_bars, s["end_bar"] / n_bars, float(i == 0), float(i == k - 1), float(i == 1),
            float(i == k - 2), s["bars"] / 16, ez[i], s["energy_slope"],
            p[i], p[i - 1] if i else 0.0, p[i + 1] if i + 1 < k else 0.0, p[i + 2] if i + 2 < k else 0.0,
            gp, len(g) / 4, float(len(g) == 1), occ / 3, float(occ == 0),
            float(i < first_hi), float(i > second_hi), float(i in hi), float(i + 1 in hi), float(i - 1 in hi),
            float(i + 1 < k and gid[i + 1] == gid[i]), float(i and gid[i - 1] == gid[i]),
            float(i + 1 < k and gid[i + 1] == gid[0]), float(gid[i] == gid[0] and i > 0),
            float(gid[i] == gid[-1] and i < k - 1),
        ], L[i], L[i - 1] if i else np.zeros(len(LEVELS)), L[i + 1] if i + 1 < k else np.zeros(len(LEVELS))]))
    return np.array(rows)


def fit(X, y, C=0.3):
    """y: 役割の名前の列"""
    from sklearn.linear_model import LogisticRegression
    X = np.asarray(X, float)
    mean, std = X.mean(0), X.std(0) + 1e-9
    yi = np.array([ROLES.index(r) for r in y])
    clf = LogisticRegression(C=C, max_iter=5000).fit((X - mean) / std, yi)
    coef = np.zeros((len(ROLES), X.shape[1]))
    icpt = np.full(len(ROLES), -30.0)             # 学習データに無い役割は出さない
    for row, cls in enumerate(clf.classes_):
        coef[cls], icpt[cls] = (clf.coef_[row], clf.intercept_[row]) if len(clf.classes_) > 2 else (
            (clf.coef_[0] if row else -clf.coef_[0]), (clf.intercept_[0] if row else -clf.intercept_[0]))
    return {"version": VERSION, "roles": ROLES, "coef": coef.tolist(), "intercept": icpt.tolist(),
            "mean": mean.tolist(), "std": std.tolist()}


def predict(model, X):
    X = (np.asarray(X, float) - np.array(model["mean"])) / np.array(model["std"])
    z = X @ np.array(model["coef"]).T + np.array(model["intercept"])
    z -= z.max(1, keepdims=True)
    P = np.exp(z)
    return P / P.sum(1, keepdims=True)


def decide(sections, P, share=1.0, fixed=None):
    """確率 → 役割。同じグループの区間どうしで、A/B/サビ/Cメロ の確率を持ち寄ってそろえる。
    fixed: 区間ごとに決まっている役割（サビの判定で決めたサビ・落ちサビ。None の区間をモデルで決める）。
    fixed が無いときは、サビが1つも無ければサビの確率（グループ平均）が一番高いグループをサビにする"""
    k = len(sections)
    P = np.asarray(P, float)
    if fixed is not None:          # サビ以外の区間ではサビ・落ちサビを選ばない
        P = P.copy()
        for c in ("chorus", "chorus_drop"):
            P[[i for i in range(k) if fixed[i] is None], ROLES.index(c)] = 0.0
        P = P / (P.sum(1, keepdims=True) + 1e-12)
    logP = np.log(P + 1e-6)
    gid = [s["gid"] for s in sections]
    groups = {}
    for i, g in enumerate(gid):
        groups.setdefault(g, []).append(i)
    shared_idx = [ROLES.index(r) for r in SHARED]
    out = []
    for i in range(k):
        sc = logP[i].copy()
        if fixed is not None and fixed[i] is not None:
            out.append(fixed[i])
            continue
        others = [j for j in groups[gid[i]] if j != i and (fixed is None or fixed[j] is None)]
        if others:
            sc[shared_idx] += share * logP[others][:, shared_idx].mean(0)
        out.append(ROLES[int(np.argmax(sc))])
    if fixed is None and not any(r in ("chorus", "chorus_drop") for r in out):
        ci = ROLES.index("chorus")
        best = max(groups, key=lambda g: float(np.mean(np.asarray(P)[groups[g], ci])))
        for i in groups[best]:
            out[i] = "chorus"
    return out


def load_model(path=None, variant=""):
    from ..config import pick_path
    p = Path(path) if path else pick_path(MODEL_PATH, DEFAULT_MODEL_PATH, variant)
    if not p.exists():
        return None
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return m if m.get("version") == VERSION and m.get("enabled", True) else None
