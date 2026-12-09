"""つなぎ目の点数の重みを、人の評価から学習する。

つなぎ候補の点数は「手がかり（特徴）× 重み」の合計（mixplan.candidate_links）。
最初の重みは手で決めた値（DEFAULT_WEIGHTS）。ミックスを聞いた人の評価を data/feedback.jsonl に貯め、
「どちらのつなぎ目の方が良いか」の比較（ペア）にして重みを学び直す。

- 学習: P(良い方が勝つ) = sigmoid(SCALE × 重み・(良い方の特徴 − 悪い方の特徴)) を最大にする（Bradley–Terry）。
  データが少ないうちは手で決めた重みから離れすぎないよう、元の重みへの引き戻し（L2）を入れる。
  → 評価が少なければほぼ元のまま、増えるほど評価に合わせて動く。
- 採点: 評価ごと（1回のミックス分）に外して学習 → 外した評価のペアを当てられるか（一致率）。
  元の重みでの一致率と並べて、学習で良くなったかを確かめる。
"""
import json
import time
from pathlib import Path

import numpy as np

from .config import DATA_DIR

FEATURES = ["tempo", "key", "energy", "conf",
            "out_chorus", "out_outro", "in_chorus", "in_start", "in_verse", "later_entry"]
FEATURE_JA = {"tempo": "テンポの近さ", "key": "キーの相性", "energy": "音の勢いのつながり",
              "conf": "区切りの確かさ", "out_chorus": "サビ終わりで出る", "out_outro": "アウトロで出る",
              "in_chorus": "サビ頭から入る", "in_start": "曲の頭から入る", "in_verse": "Aメロ頭から入る",
              "later_entry": "2回目以降の区間から入る"}
# 手で決めた重み（mixplan の元の値と同じ）
DEFAULT_WEIGHTS = {"tempo": 0.30, "key": 0.30, "energy": 0.25, "conf": 0.15,
                   "out_chorus": 0.08, "out_outro": 0.02, "in_chorus": 0.06, "in_start": 0.06,
                   "in_verse": 0.03, "later_entry": -0.05}

# 「微妙」の理由。choice=False は「つなぐ位置の選び方」ではなく解析や鳴らし方の問題なので、重みの学習には使わない
REASONS = {
    "beat": {"label": "拍がずれた・リズムがぶつかる", "choice": False},
    "section": {"label": "区切りの位置がずれている", "choice": False},
    "out": {"label": "出るところが変（早い・遅い）", "choice": True},
    "in": {"label": "入るところが変", "choice": True},
    "key": {"label": "キーが合わない・音がにごる", "choice": True},
    "tempo": {"label": "テンポの差が気になる", "choice": True},
    "energy": {"label": "勢い・音量がちぐはぐ", "choice": True},
    "pair": {"label": "曲どうしが合わない", "choice": True},
    "style": {"label": "つなぎ方（重ね方・切り替え）が変", "choice": False},
}
ANALYSIS_REASONS = {"beat", "section"}     # 曲の解析（拍・構成）を見直した方がよいもの

FEEDBACK_PATH = DATA_DIR / "feedback.jsonl"
MODEL_PATH = DATA_DIR / "link_model.json"
# 配布物に同梱した学習済みの重み（作者のチームの評価から学んだもの）。自分の評価で学び直すと MODEL_PATH が優先される
BUNDLED_PATH = Path(__file__).resolve().parent / "default_link_model.json"

SCALE = 20.0     # 点数の差（0.1 くらい）を確率に直すときの倍率
PRIOR = 5.0      # 元の重みへの引き戻しの強さ（評価が少ないうちはほぼ元のまま）
# 評価の種類ごとのペアの重み（はっきりした選択ほど重く）
W_PICK = 1.0     # 候補を選び直した／「こっちが良い」と選んだ
W_GOOD = 0.5     # 「良い」→ 選ばれなかった候補より良い
W_BAD = 0.3      # 「微妙」→ 次点の候補の方がましだったかもしれない
W_RIVAL = 0.8    # お試しで流した候補 と 本来の1位 の比較


def vec(features):
    return np.array([float((features or {}).get(k, 0.0)) for k in FEATURES])


def score(features, weights=None):
    w = weights or current_weights()
    return float(sum(w.get(k, 0.0) * float((features or {}).get(k, 0.0)) for k in FEATURES))


# 同時には 1つしか立たない手がかり（出る位置・入る位置の種類）
_EXCLUSIVE = [("out_chorus", "out_outro"), ("in_chorus", "in_start", "in_verse")]


def ideal_score(weights=None):
    """その重みで取りうる一番高い点数（テンポ・キー・勢い・区切りがすべて満点で、一番得な出入りの位置）。
    「相性 ○%」をこれで割って出す（点数は 1 を超えることがあり、そのまま % にすると上位がみな 100% になる）"""
    w = weights or current_weights()
    excl = {k for g in _EXCLUSIVE for k in g}
    total = sum(max(0.0, w.get(k, 0.0)) for k in FEATURES if k not in excl)
    total += sum(max(0.0, *(w.get(k, 0.0) for k in g)) for g in _EXCLUSIVE)
    return total


def fit_percent(score_, weights=None):
    """つなぎ目の点数 → 理想のつなぎに対する割合（0〜1）"""
    ideal = ideal_score(weights)
    return min(1.0, max(0.0, score_ / ideal)) if ideal > 0 else 0.0


# ---------------------------------------------------------------- 重みの読み込み
_cache = {"mtime": None, "model": None}


def load_model(path=None):
    p = Path(path or MODEL_PATH)
    if path is None and not p.exists():
        p = Path(BUNDLED_PATH)
    if not p.exists():
        return None
    m = p.stat().st_mtime
    if _cache["mtime"] != m or _cache.get("path") != str(p):
        try:
            _cache.update(mtime=m, path=str(p), model=json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None
    return _cache["model"]


def current_weights():
    m = load_model()
    if m and m.get("use", True) and m.get("weights"):
        return {k: float(m["weights"].get(k, DEFAULT_WEIGHTS[k])) for k in FEATURES}
    return dict(DEFAULT_WEIGHTS)


def model_info():
    m = load_model()
    if not (m and m.get("use", True) and m.get("weights")):
        return {"source": "default", "n_feedback": count_feedback()}
    if Path(_cache.get("path") or "") == Path(BUNDLED_PATH):
        return {"source": "bundled", "n_pairs": m.get("n_pairs"), "n_feedback": count_feedback(),
                "trained_at": m.get("trained_at"), "accuracy": m.get("accuracy")}
    return {"source": "learned", "n_pairs": m.get("n_pairs"), "n_feedback": m.get("n_feedback"),
            "trained_at": m.get("trained_at"), "accuracy": m.get("accuracy")}


# ---------------------------------------------------------------- 評価の保存
def record(entry, path=None):
    """1回分の評価（1つのミックス）を追記する"""
    p = Path(path or FEEDBACK_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    import uuid
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "id": uuid.uuid4().hex[:10], **entry}
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def clean_reasons(reasons):
    return [r for r in dict.fromkeys(reasons or []) if r in REASONS]


def add_reasons(feedback_id, k, reasons, path=None):
    """送ったあとの評価に「微妙」の理由を足す（再生中に 👎 を押してから選ぶ用）。追記するだけで、読むときにまとめる"""
    p = Path(path or FEEDBACK_PATH)
    if not any(r.get("id") == feedback_id for r in load_feedback(p)):
        raise KeyError(feedback_id)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "reasons", "ref": feedback_id, "k": k, "reasons": clean_reasons(reasons),
                            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}, ensure_ascii=False) + "\n")


def load_feedback(path=None):
    p = Path(path or FEEDBACK_PATH)
    if not p.exists():
        return []
    out, extra = [], []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            (extra if r.get("type") == "reasons" else out).append(r)
    by_id = {r.get("id"): r for r in out if r.get("id")}
    for x in extra:                          # あとから足した理由（同じつなぎ目なら最後のもの）
        rec = by_id.get(x.get("ref"))
        for l in (rec or {}).get("links", []):
            if l.get("k") == x.get("k"):
                l["reasons"] = x.get("reasons") or []
    return out


def reason_summary(records=None):
    """「微妙」の理由の集計と、解析を見直した方がよい曲（拍・区切りの理由が付いた曲）"""
    records = load_feedback() if records is None else records
    counts = {k: 0 for k in REASONS}
    n_bad = n_with = 0
    songs = {}
    for rec in records:
        ids = rec.get("songs") or []
        for l in rec.get("links", []):
            if l.get("rating") != "bad":
                continue
            n_bad += 1
            rs = clean_reasons(l.get("reasons"))
            n_with += bool(rs)
            for r in rs:
                counts[r] += 1
            k = l.get("k")
            if not isinstance(k, int) or k + 1 >= len(ids):
                continue
            # どちらの曲の問題か: 出る位置 → 前の曲、入る位置 → 後の曲、拍・区切り → 両方
            for r in rs:
                who = [ids[k]] if r == "out" else [ids[k + 1]] if r == "in" else ids[k:k + 2] if r in ANALYSIS_REASONS else []
                for sid in who:
                    songs.setdefault(sid, {}).setdefault(r, 0)
                    songs[sid][r] += 1
    return {"bad": n_bad, "with_reason": n_with, "counts": counts, "songs": songs}


def count_feedback(path=None):
    return len(load_feedback(path))


# ---------------------------------------------------------------- お試しモード（バンディット）
EXPLORE_MAX = 0.5      # 評価が無いうちに、つなぎ目ごとに2位以下を試す確率
EXPLORE_MIN = 0.1      # 評価が増えても、これくらいは試し続ける
EXPLORE_HALF = 20      # 評価がこの回数たまると、試す確率が半分くらいになる
EXPLORE_MARGIN = 0.08  # 1位との点数差がこれ以内の候補だけ試す（明らかに悪い候補は流さない）


def explore_rate(n=None):
    n = count_feedback() if n is None else n
    return max(EXPLORE_MIN, EXPLORE_MAX * EXPLORE_HALF / (EXPLORE_HALF + n))


def pick_explore(plan, keys, fixed=(), rate=None):
    """つなぎ目ごとに、確率 rate で「1位に点数が近い別の候補」を選ぶ。
    同じ曲の組み合わせなら、評価が増えるまでは同じ結果になるよう乱数を固定する（設定を変えても揺れない）。
    戻り値 {つなぎ目の番号: (試す候補, 本来の1位)}"""
    import random
    n = count_feedback()
    rate = explore_rate(n) if rate is None else rate
    rng = random.Random(f"{list(keys)}|{n}")
    out = {}
    for k, t in enumerate(plan["transitions"]):
        r = rng.random()
        if k in fixed or t.get("manual") or r >= rate:
            continue
        near = [c for c in t.get("alternatives", []) if not c.get("manual") and c.get("features")
                and c["score"] >= t["score"] - EXPLORE_MARGIN]
        if near:
            alt = near[rng.randrange(min(2, len(near)))]       # 2位か3位
            out[k] = (alt, {"kind": t["kind"], "out": t["out"], "in": t["in"], "features": t.get("features")})
    return out


def pairs_from_feedback(records):
    """評価 → (良い方の特徴, 悪い方の特徴, 重み, まとまりの番号) のリスト

    1件の評価 = {"links": [{"chosen": {...features}, "rating": "good"|"bad"|None,
                            "better": {...features}|None, "others": [{...features}, ...]}, ...]}
    - better があれば: better > chosen（はっきりした選択）
    - good: chosen > others（選ばれなかった候補より良かった）
    - bad で better なし: others の上位2つ > chosen（弱め）
    - お試し（rival = 本来の1位）: good なら chosen > rival、bad なら rival > chosen（1位と2位の直接比較）
    - bad の理由が「拍・区切りのずれ・つなぎ方」だけなら使わない（選んだ位置のせいではないので）
    """
    pairs = []
    for g, rec in enumerate(records):
        for l in rec.get("links", []):
            ch = l.get("chosen")
            if not ch:
                continue
            rs = clean_reasons(l.get("reasons"))
            if l.get("rating") == "bad" and rs and not any(REASONS[r]["choice"] for r in rs) and not l.get("better"):
                continue      # 拍のずれ・区切りのずれ・鳴らし方だけが理由なら、位置の選び方の評価には使わない
            others = [o for o in (l.get("others") or []) if o]
            if l.get("better"):
                pairs.append((l["better"], ch, W_PICK, g))
            rv = l.get("rival")
            if rv and l.get("rating") == "good":
                pairs.append((ch, rv, W_RIVAL, g))
            elif rv and l.get("rating") == "bad" and not l.get("better"):
                pairs.append((rv, ch, W_RIVAL, g))
            if l.get("rating") == "good":
                pairs += [(ch, o, W_GOOD, g) for o in others]
            elif l.get("rating") == "bad" and not l.get("better"):
                pairs += [(o, ch, W_BAD, g) for o in others[:2]]
    return pairs


# ---------------------------------------------------------------- 学習
def fit(pairs, prior=None, lam=PRIOR, steps=400, lr=0.05):
    """ペアから重みを学ぶ。prior（元の重み）から離れるほど罰を与える"""
    w0 = vec(prior or DEFAULT_WEIGHTS)
    if not pairs:
        return dict(zip(FEATURES, w0.tolist()))
    D = np.array([vec(a) - vec(b) for a, b, _, _ in pairs])
    c = np.array([p[2] for p in pairs], dtype=float)
    w = w0.copy()
    for _ in range(steps):
        z = SCALE * D @ w
        p = 1.0 / (1.0 + np.exp(np.clip(z, -30, 30)))      # = 1 - sigmoid(z)
        grad = -SCALE * (D * (c * p)[:, None]).sum(0) / c.sum() + 2 * lam * (w - w0) / max(1.0, c.sum())
        w -= lr * grad
    return {k: round(float(v), 4) for k, v in zip(FEATURES, w)}


def agreement(pairs, weights):
    """重み付きのペア一致率（良い方の点数が高いか）"""
    if not pairs:
        return None
    w = vec(weights)
    ok = sum(c for a, b, c, _ in pairs if (vec(a) - vec(b)) @ w > 0)
    tie = sum(c * 0.5 for a, b, c, _ in pairs if (vec(a) - vec(b)) @ w == 0)
    return (ok + tie) / sum(p[2] for p in pairs)


def cross_validate(pairs):
    """評価1件（ミックス1回）ずつ外して学習 → 外した分を当てられたか。元の重みと比べる"""
    groups = sorted({p[3] for p in pairs})
    if len(groups) < 2:
        return None
    hit_l = hit_d = tot = 0.0
    for g in groups:
        train = [p for p in pairs if p[3] != g]
        test = [p for p in pairs if p[3] == g]
        w = fit(train)
        tw = sum(p[2] for p in test)
        hit_l += agreement(test, w) * tw
        hit_d += agreement(test, DEFAULT_WEIGHTS) * tw
        tot += tw
    return {"learned": round(hit_l / tot, 3), "default": round(hit_d / tot, 3), "groups": len(groups)}


def learn(records=None, min_pairs=3, path=None, extra_pairs=None):
    """評価を読み込んで学習し、data/link_model.json に保存する。結果の要約を返す"""
    if records is None:
        from . import collected              # ほかの人が送ってくれた「良い／微妙」も使う
        records = load_feedback() + collected.feedback()
    pairs = pairs_from_feedback(records) + list(extra_pairs or [])
    if len(pairs) < min_pairs:
        return {"saved": False, "n_pairs": len(pairs), "n_feedback": len(records),
                "message": f"評価がまだ少ないので学習しません（ペア {len(pairs)} / {min_pairs}）"}
    w = fit(pairs)
    cv = cross_validate(pairs)
    model = {"weights": w, "default": DEFAULT_WEIGHTS, "n_pairs": len(pairs), "n_feedback": len(records),
             "trained_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "accuracy": cv,
             "train_agreement": {"learned": round(agreement(pairs, w), 3),
                                 "default": round(agreement(pairs, DEFAULT_WEIGHTS), 3)},
             "use": True}
    p = Path(path or MODEL_PATH)
    p.write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"saved": True, **model}


def describe_weights(w):
    lines = []
    for k in FEATURES:
        d = w[k] - DEFAULT_WEIGHTS[k]
        mark = "" if abs(d) < 0.005 else (" ↑" if d > 0 else " ↓")
        lines.append(f"  {FEATURE_JA[k]:<14} {DEFAULT_WEIGHTS[k]:+.3f} → {w[k]:+.3f}{mark}")
    return "\n".join(lines)


# ---------------------------------------------------------------- シートのつなぎメモもお手本にする
W_MEMO = 0.5     # シートのつなぎメモ（人が決めた位置）> 自動の上位候補


def memo_pairs(con=None, n_others=5, tol=3.0):
    """シートの「つなぎメモ」を、評価と同じ形のペアにする（人の位置 > 自動の上位候補）。
    構造は自動検知のもの（発表のときと同じ条件）で候補を作る。評価が少ないうちの足し算用"""
    from .align import aligned_sections
    from .db import connect
    from .library import load_analysis
    from .mixplan import candidate_links, features_at, load_song
    from .sheet import load_cached
    con = con or connect()
    structure, lst = load_cached()
    w0 = dict(DEFAULT_WEIGHTS)
    pairs, seen, songs = [], set(), {}

    def song(title):
        if title not in songs:
            try:
                s = load_song(con, title, {})
                sh = structure.get(title)
                a = load_analysis(s.track_id) if sh else None
                songs[title] = (s, aligned_sections(sh, a)[1] if (sh and a) else 0.0)
            except (KeyError, RuntimeError):
                songs[title] = None
        return songs[title]

    for r in lst.get("routes", []):
        for ka, kb, link in ((r["root"], r["middle"], r.get("link_root_mid")),
                             (r["middle"], r["leaf"], r.get("link_mid_leaf"))):
            if not link or (ka, kb) in seen:
                continue
            seen.add((ka, kb))
            sa, sb = song(ka), song(kb)
            if not sa or not sb:
                continue
            (a, oa), (b, ob) = sa, sb
            ro, ri = link["out"] + oa, link["in"] + ob
            human = features_at(a, b, ro, ri)
            cands = sorted(candidate_links(a, b, weights=w0), key=lambda x: -x.score)
            others = [c for c in cands if abs(c.out - ro) > tol or abs(c.inn - ri) > tol][:n_others]
            g = 100000 + len(seen)
            pairs += [(human, c.features, W_MEMO, g) for c in others]
    return pairs
