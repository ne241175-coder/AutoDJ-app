"""人が直した拍（画面の「拍を直す」= data/checks/<id>.tempo.json）から学ぶ、BPM の倍・半分と小節頭の決め方。

1. 倍・半分（オクターブ）: 自動の BPM と直した BPM の比が 2 なら「倍にすべきだった」、0.5 なら「半分」、1 なら「そのまま」。
   手がかり（自動の BPM の高さ・倍テンポ候補の強さ・半分の候補の強さ・拍の裏の低音）からロジスティック回帰で当てる。
   直した曲が MIN_OCTAVE 曲以上・2種類以上の答えがあるときだけ学習し、1曲ずつ外した採点で「何もしない」より
   良いときだけ使う。
2. 小節頭: 4拍のうちどれを小節頭にするかを決める手がかり（低域のアタック・和声の変化・全帯域のアタック）の重みを、
   直した小節頭が一番多く当たるように選ぶ（重みの組み合わせを総当たり）。MIN_DOWNBEAT 曲以上で、今の重みより
   多く当たるときだけ使う。
どちらも、使うのは「これから解析する曲」（拍を直した曲は直した拍を使う）。全曲に反映するには analyze --all -f。
"""
import itertools
import json
from datetime import datetime, timezone

import numpy as np

from ..config import DATA_DIR

MODEL_PATH = DATA_DIR / "model" / "tempo.json"
MIN_OCTAVE = 8
MIN_DOWNBEAT = 5
OCTAVES = {"half": 0.5, "same": 1.0, "double": 2.0}


def load_model():
    if not MODEL_PATH.exists():
        return None
    try:
        return json.loads(MODEL_PATH.read_text(encoding="utf-8"))
    except ValueError:
        return None


def octave_features(tempo):
    """自動解析の tempo（bpm・candidates・feel）→ 手がかり"""
    bpm = float(tempo.get("bpm") or 120.0)

    def cand(ratio):
        for b, sc in tempo.get("candidates") or []:
            if abs(b / bpm - ratio) < 0.05:
                return float(sc)
        return 0.0
    feel = tempo.get("feel") or {}
    return [np.log2(bpm / 120.0), cand(2.0), cand(0.5), float(feel.get("low_off") or 0.0),
            float(feel.get("double") or 0.0)]


def octave_label(auto_bpm, bpm):
    r = bpm / auto_bpm
    for k, v in OCTAVES.items():
        if abs(r / v - 1) < 0.06:
            return k
    return None


def predict_octave(model, tempo):
    """倍・半分にするなら 2.0 / 0.5、そのままなら 1.0"""
    m = (model or {}).get("octave")
    if not m or not m.get("enabled"):
        return 1.0
    x = (np.array(octave_features(tempo)) - np.array(m["mean"])) / np.array(m["std"])
    z = np.array(m["coef"]) @ x + np.array(m["intercept"])
    p = np.exp(z - z.max())
    p /= p.sum()
    k = m["classes"][int(np.argmax(p))]
    return OCTAVES[k] if p.max() >= 0.6 else 1.0


def downbeat_weights(model):
    m = (model or {}).get("downbeat")
    return m["weights"] if m and m.get("enabled") else None


def _fit_octave(X, y, C=0.5):
    from sklearn.linear_model import LogisticRegression
    X = np.asarray(X, float)
    mean, std = X.mean(0), X.std(0) + 1e-9
    clf = LogisticRegression(C=C, max_iter=3000).fit((X - mean) / std, y)
    coef = clf.coef_ if len(clf.classes_) > 2 else np.vstack([-clf.coef_[0], clf.coef_[0]])
    icpt = clf.intercept_ if len(clf.classes_) > 2 else np.array([-clf.intercept_[0], clf.intercept_[0]])
    return {"classes": [str(c) for c in clf.classes_], "coef": coef.tolist(), "intercept": icpt.tolist(),
            "mean": mean.tolist(), "std": std.tolist()}


def learn(tempos, log=print):
    """tempos: checks.all_tempos() の値のリスト。戻り値: 保存したモデル（学ぶものが無ければ None）"""
    out = {"trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n_checked": len(tempos)}
    # 1. 倍・半分
    rows = [(octave_features(t["auto_tempo"]), octave_label(t["auto_bpm"], t["bpm"]), t["auto_tempo"])
            for t in tempos if t.get("auto_tempo") and t.get("auto_bpm")]
    rows = [r for r in rows if r[1]]
    if len(rows) >= MIN_OCTAVE and len({r[1] for r in rows}) >= 2:
        X, y = [r[0] for r in rows], [r[1] for r in rows]
        hit = 0
        for k in range(len(rows)):
            Xk, yk = [x for j, x in enumerate(X) if j != k], [v for j, v in enumerate(y) if j != k]
            if len(set(yk)) < 2:
                hit += y[k] == yk[0]
                continue
            m = {"octave": {**_fit_octave(Xk, yk), "enabled": True}}
            pred = {v: k_ for k_, v in OCTAVES.items()}[predict_octave(m, rows[k][2])]
            hit += pred == y[k]
        base = sum(v == "same" for v in y)       # 何もしない場合に当たる数
        m = _fit_octave(X, y)
        m.update({"n": len(rows), "cv_hits": int(hit), "baseline_hits": int(base), "enabled": hit > base})
        out["octave"] = m
        log(f"BPM の倍・半分: 直した {len(rows)} 曲で、1曲ずつ外した採点 {hit}/{len(rows)} 曲当たり"
            f"（何もしないと {base}）→ {'使う' if m['enabled'] else '使わない'}")
    elif rows:
        log(f"BPM の倍・半分: 直した曲が {len(rows)} 曲（{MIN_OCTAVE} 曲以上・倍や半分の直しが混ざると学習します）")
    # 2. 小節頭: 直した小節頭が、自動の拍の 4 つの位置のどれだったか
    drows = [(t["auto_phase_feats"], t["true_phase"]) for t in tempos
             if t.get("auto_phase_feats") and t.get("true_phase") is not None]
    if len(drows) >= MIN_DOWNBEAT:
        def hits(w):
            n = 0
            for pf, tp in drows:
                sc = [w["low"] * pf["low"][p] + w["nov"] * pf["nov"][p] + w["full"] * pf["full"][p] for p in range(4)]
                n += int(np.argmax(sc)) == tp
            return n
        grid = (0.0, 0.25, 0.5, 1.0, 1.5, 2.0)
        cands = [{"low": a, "nov": b, "full": c} for a, b, c in itertools.product(grid, grid, grid) if a + b + c > 0]
        from .rhythm import DOWNBEAT_WEIGHTS
        now = hits(DOWNBEAT_WEIGHTS)
        best = max(cands, key=hits)
        out["downbeat"] = {"weights": best, "hits": hits(best), "baseline_hits": now, "n": len(drows),
                           "enabled": hits(best) > now}
        log(f"小節頭: 直した {len(drows)} 曲で、今の重み {now} 曲当たり → 学習した重み {hits(best)} 曲"
            f"（{'使う' if hits(best) > now else '使わない'}）")
    elif drows:
        log(f"小節頭: 直した曲が {len(drows)} 曲（{MIN_DOWNBEAT} 曲以上で学習します）")
    if "octave" not in out and "downbeat" not in out:
        return None
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    MODEL_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
