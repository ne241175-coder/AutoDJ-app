"""サビの判定（区間ごとに「サビである確率」を出す）。

ルール（assign_roles）は「繰り返し度と音量」の2つだけで決めていた。ここでは区間ごとに
  - その区間の小節の特徴量（boundary_model の bar_features）の平均
  - 区間の長さ・位置・音量・音量の上がり下がり・同じグループの数
  - 「同じ流れが曲の別の場所に何回、どれだけそっくりに出てくるか」（和声＋音色を時間をそろえて比べる）
  - 歌の帯域の大きさ
を並べ、シートの構成（人が付けたサビ）を正解にしたロジスティック回帰で確率にする。
モデルは `learn` で学習する（data/model/chorus.json。無ければ同梱の default_chorus_model.json、それも無ければルールのまま）。

2026-11 時点（シート49曲、1曲ずつ外して採点）: サビ頭の 検出率 0.58→0.60 / 正しさ 0.63→0.78 / F 0.60→0.68
特徴量は解析結果に残す（structure.chorus_features）ので、学習し直したあとは音源を読み直さずにラベルだけ付け直せる。
"""
import json
from pathlib import Path

import numpy as np

from ..config import DATA_DIR

MODEL_PATH = DATA_DIR / "model" / "chorus.json"
DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "default_chorus_model.json"
VERSION = 3      # 特徴量の並びを変えたら上げる（v3: 次の区間の頭の小節・音源分離の特徴）
SPAN = 8         # 比べる長さ（小節）の上限


def _repeats(S, i0, i1):
    """区間 [i0, i1) の頭 L 小節と同じ流れが、曲の別の場所（重ならない所）に出てくる強さ。上位4か所"""
    n = S.shape[0]
    L = max(2, min(SPAN, i1 - i0, n - i0))
    sims = []
    for j in range(0, n - L + 1):
        if abs(j - i0) < L:
            continue
        sims.append((float(np.mean([S[i0 + t, j + t] for t in range(L)])), j))
    sims.sort(reverse=True)
    taken, top = [], []
    for v, j in sims:
        if all(abs(j - k) >= L for k in taken):
            taken.append(j)
            top.append(v)
            if len(top) >= 4:
                break
    return top


def section_features(sections, F, chroma, mfcc, feature_names):
    """区間ごとの特徴量 (区間数 x 次元)。
    F: 小節ごとの特徴量（bar_features ＋ extra）, chroma: 正規化済みクロマ (12 x n), mfcc: 行ごとに標準化した MFCC"""
    F = np.asarray(F, float)
    n = min(len(F), chroma.shape[1])
    if not sections or n < 8:
        return []
    C = chroma[:, :n] / (np.linalg.norm(chroma[:, :n], axis=0) + 1e-9)
    M = mfcc[:, :n] / (np.linalg.norm(mfcc[:, :n], axis=0) + 1e-9)
    S = 0.7 * (C.T @ C) + 0.3 * (M.T @ M)

    def col(name):
        return F[:n, feature_names.index(name)] if name in feature_names else np.zeros(n)
    voc, lvl = col("vocal_lvl"), col("rms_lvl")

    rep = np.array([s.get("repetition", 0.0) for s in sections])
    en = np.array([s["energy"] for s in sections])
    rank = en.argsort().argsort() / len(sections)
    groups = {}
    for s in sections:
        groups[s["group"]] = groups.get(s["group"], 0) + 1

    def z(x, v):
        return (v - x.mean()) / (x.std() + 1e-9)
    base, rp = [], []
    for i, s in enumerate(sections):
        a, b = s["start_bar"], max(s["start_bar"] + 1, min(s["end_bar"], n))
        a = min(a, n - 1)
        g = groups[s["group"]]
        nxt = F[b] if b < n else np.zeros(F.shape[1])      # 次の区間の頭（B の終わりのフィル・サビ頭のクラッシュ）
        base.append(np.concatenate([F[a:b].mean(0), F[a], nxt, [
            s.get("group_similarity") or 0.0,
            z(rep, s.get("repetition", 0.0)), z(en, s["energy"]), s["low_energy"], s["energy_slope"], s["bars"] / 16,
            g, float(2 <= g <= 4), i / len(sections), float(i == 0), float(i == len(sections) - 1),
            rank[i],
            (sections[i + 1]["energy"] - s["energy"]) if i + 1 < len(sections) else 0.0,
            (s["energy"] - sections[i - 1]["energy"]) if i else 0.0,
        ]]))
        top = _repeats(S, a, b)
        rp.append([top[0] if top else 0.0, np.mean(top[:2]) if top else 0.0, np.mean(top[:3]) if top else 0.0,
                   sum(v > 0.8 for v in top), sum(v > 0.7 for v in top),
                   voc[a:b].mean(), lvl[a:b].mean(), voc[a:b].mean() - voc.mean()])
    R = np.array(rp, float)
    R = np.hstack([R, (R - R.mean(0)) / (R.std(0) + 1e-9)])     # 曲の中での相対値も
    return np.round(np.hstack([np.array(base), R]), 4).tolist()


# ---------- グループ分けの設定（learn で正解に合わせて選ぶ） ----------
LABEL_PARAMS_PATH = DATA_DIR / "model" / "labels.json"
DEFAULT_LABEL_PARAMS_PATH = Path(__file__).resolve().parent / "default_label_params.json"


def load_label_params(variant=""):
    from ..config import variant_path
    from .labels import GROUP_THRESHOLD
    cands = ([variant_path(LABEL_PARAMS_PATH, variant), variant_path(DEFAULT_LABEL_PARAMS_PATH, variant)] if variant else []) \
        + [LABEL_PARAMS_PATH, DEFAULT_LABEL_PARAMS_PATH]
    for p in cands:
        if p.exists():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                return {"group_threshold": float(d.get("group_threshold", GROUP_THRESHOLD)),
                        "similarity": d.get("similarity", "base"), "align_repeats": bool(d.get("align_repeats", False))}
            except (ValueError, TypeError):
                pass
    return {"group_threshold": GROUP_THRESHOLD, "similarity": "base"}


# ---------- モデル ----------
def load_model(path=None, variant=""):
    from ..config import pick_path
    p = Path(path) if path else pick_path(MODEL_PATH, DEFAULT_MODEL_PATH, variant)
    if not p.exists():
        return None
    m = json.loads(p.read_text(encoding="utf-8"))
    return m if m.get("version") == VERSION and m.get("enabled", True) else None


def predict(model, X):
    X = (np.asarray(X, float) - np.array(model["mean"])) / np.array(model["std"])
    return 1 / (1 + np.exp(-(X @ np.array(model["coef"]) + model["intercept"])))


def fit(X, y, C=0.1):
    from sklearn.linear_model import LogisticRegression
    X = np.asarray(X, float)
    mean, std = X.mean(0), X.std(0) + 1e-9
    clf = LogisticRegression(C=C, max_iter=5000).fit((X - mean) / std, y)
    return {"version": VERSION, "coef": clf.coef_[0].tolist(), "intercept": float(clf.intercept_[0]),
            "mean": mean.tolist(), "std": std.tolist()}


def apply(structure, model=None):
    """解析結果の structure にモデルのサビ判定を反映する（chorus_prob と role を書き換える）。
    モデルが無い・特徴量が無い・数が合わないときは何もしない。戻り値: 反映したか"""
    model = model if model is not None else load_model()
    secs, X = structure.get("sections") or [], structure.get("chorus_features") or []
    if model is None or not secs or len(X) != len(secs) or len(X[0]) != len(model["mean"]):
        return False
    p = predict(model, X)
    thr = model.get("threshold", 0.5)
    for s, v in zip(secs, p):
        s["chorus_prob"] = round(float(v), 3)
        if v >= thr:
            s["role"] = "chorus"
        elif s["role"] == "chorus":
            s["role"] = "verse"
    structure["role_source"] = "model"
    return True
