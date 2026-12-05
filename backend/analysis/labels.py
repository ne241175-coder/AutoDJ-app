"""区間のグループ分け（同じ部分には同じラベル）と、役割（イントロ / A / B / サビ / 落ちサビ / Cメロ / 間奏 / アウトロ）。

v0.5 で作り直した。以前は区間の「平均の」和声・音色で貪欲にまとめていたため、
  - 2回目のサビが1回目と別のグループになる（区切りが1小節ずれる・ラスサビだけ転調する、で平均が変わる）
  - サビが1つも見つからない曲がある
ことが多かった。

グループ分け
  - 小節ごとの自己類似（和声＋音色）。和声は「キーをずらしても同じか」も見る（ラスサビの半音・全音上げ転調）
  - 2つの区間を「頭をそろえて」「お尻をそろえて」「±1小節ずらして」重ね、同じ流れがいちばん続く重ね方の類似度を使う
    （区切りが1小節ずれても、長さが違っても＝ラスサビが倍の長さでも、同じ部分と分かる）
  - 曲の中で相対化（その曲の区間どうしの類似度の分布の中で、どれだけ上か）してから、平均連結のクラスタリング

役割（音楽の型を手がかりにする）
  - サビ: 区間ごとのサビの確率（chorus_model。学習前はルール）をグループで平均し、高いグループをサビにする。
    どの曲にもサビは少なくとも1グループある。同じグループの区間は全部サビ（同じ部分には同じラベル）。
    そのうち音量とドラムが他の回より大きく下がる回は「落ちサビ」
  - B: サビの直前に来ることが多いグループ（サビへの助走）
  - A: イントロのあと最初に出てくる、サビでも B でもないグループ。同じグループは全部 A
  - Cメロ: 後半（2回目のサビより後）に1回だけ出てくる、歌のある区間
  - 間奏: 曲の途中の、歌の帯域が弱い区間
  - イントロ / アウトロ: 曲頭・曲尾の、サビ以外の区間
"""
import numpy as np

ROLE_JA = {"intro": "イントロ", "verse": "Aメロ", "prechorus": "Bメロ", "bridge": "Cメロ",
           "chorus": "サビ", "chorus_drop": "落ちサビ", "interlude": "間奏", "outro": "アウトロ"}
# シートの構成のラベル → 役割（sheet.ROLE と同じ）
SHEET_ROLE = {"イントロ": "intro", "A": "verse", "B": "prechorus", "Cメロ": "bridge", "サビ": "chorus",
              "落ちサビ": "chorus_drop", "間奏": "interlude", "アウトロ": "outro"}

GROUP_THRESHOLD = 0.55   # 相対類似度がこれ以上ならまとめる（learn で正解に合わせて選び直す）
BUILD_ENERGY = 0.08      # B→サビ: 次の区間のエネルギー（曲内で 0〜1）がこれ以上上がる
BUILD_PROB = 0.1         # B→サビ: 次の区間のサビの確率がこれ以上上がる
OUTLIER_PROB = 0.5       # サビのグループの中の外れ: 確率がグループ平均のこの割合未満
OUTLIER_ENERGY = 0.1     # 〃: エネルギーがグループの中央値よりこれ以上小さい


# ---------- 区間どうしの類似度 ----------
SIMILARITIES = ("base", "seq", "vocal")


def _seq_sim(X, transpose=True):
    """小節を4つに分けたクロマ (n x 4 x 12) どうしの類似度。曲の平均を引いてから比べる（コードの違いを強調）。
    transpose=True ならキーをずらしても比べる（転調したラスサビ）"""
    X = np.asarray(X, float)
    X = X - X.reshape(-1, 12).mean(0)
    Xn = X / (np.linalg.norm(X, axis=2, keepdims=True) + 1e-9)
    A = Xn.reshape(len(X), -1)
    S = A @ A.T / 4
    if transpose:
        for k in range(1, 12):
            S = np.maximum(S, 0.97 * (A @ np.roll(Xn, k, axis=2).reshape(len(X), -1).T / 4))
    return (S + 1) / 2


def bar_similarity(ch, mf, bd=None, mode="base"):
    """小節×小節の類似度（0〜1くらい）。ch: 正規化クロマ (12 x n), mf: 行ごとに標準化した MFCC (13 x n)
    mode: base = 小節平均の和声＋音色 / seq = 拍ごとの低音（根音）と高音（メロディ）＋音色 /
          vocal = 音源分離した歌のメロディとベース＋音色（分離が無い曲は seq、seq の材料も無ければ base）"""
    M = mf / (np.linalg.norm(mf, axis=0, keepdims=True) + 1e-9)
    Smf = (M.T @ M + 1) / 2
    n = ch.shape[1]
    bd = bd or {}

    def ok(k):
        return k in bd and len(bd[k]) == n
    if mode == "vocal" and ok("vocal4") and ok("sbass4"):
        return (_seq_sim(bd["vocal4"]) + _seq_sim(bd["sbass4"]) + Smf) / 3
    if mode in ("seq", "vocal") and ok("bass4") and ok("treble4"):
        return (_seq_sim(bd["bass4"]) + _seq_sim(bd["treble4"]) + Smf) / 3
    C = ch / (np.linalg.norm(ch, axis=0, keepdims=True) + 1e-9)
    S0 = C.T @ C
    # キーをずらしたときの和声の類似（転調したサビ）。ずらした方は少しだけ割り引く
    Sk = np.max([C.T @ np.roll(C, k, axis=0) for k in range(1, 12)], axis=0)
    Sch = np.maximum(S0, 0.97 * Sk)
    return 0.6 * Sch + 0.4 * Smf


def section_similarity(sections, S):
    """区間×区間の類似度。2つの区間をいくつかの重ね方で並べ、対応する小節の類似度の平均が最大のもの"""
    k = len(sections)
    n = S.shape[0]
    out = np.eye(k)
    for i in range(k):
        a, b = sections[i]["start_bar"], min(sections[i]["end_bar"], n)
        for j in range(i + 1, k):
            c, d = sections[j]["start_bar"], min(sections[j]["end_bar"], n)
            L = min(b - a, d - c)
            if L < 1:
                continue
            best = 0.0
            for x0, y0 in ((a, c), (b - L, d - L), (a + 1, c), (a, c + 1), (a - 1, c), (a, c - 1)):
                LL = min(L, n - x0, n - y0)
                if x0 < 0 or y0 < 0 or LL < max(1, L - 1):
                    continue
                v = float(np.mean(S[np.arange(x0, x0 + LL), np.arange(y0, y0 + LL)]))
                best = max(best, v)
            out[i, j] = out[j, i] = best
    return out


def relative(sim):
    """曲の中での相対的な近さ（0〜1）。区間どうしの類似度の分布の、下位25%を0・最大を1に"""
    k = len(sim)
    if k < 2:
        return np.ones((k, k))
    off = sim[~np.eye(k, dtype=bool)]
    lo, hi = np.percentile(off, 25), off.max()
    R = np.clip((sim - lo) / (hi - lo + 1e-9), 0, 1)
    np.fill_diagonal(R, 1.0)
    return R


def cluster(R, threshold=GROUP_THRESHOLD):
    """平均連結の凝集型クラスタリング。戻り値: 区間ごとのグループ番号（出てきた順に 0,1,2…）"""
    k = len(R)
    groups = [[i] for i in range(k)]
    while len(groups) > 1:
        best, pair = -1.0, None
        for x in range(len(groups)):
            for y in range(x + 1, len(groups)):
                v = float(np.mean(R[np.ix_(groups[x], groups[y])]))
                if v > best:
                    best, pair = v, (x, y)
        if best < threshold:
            break
        x, y = pair
        groups[x] = sorted(groups[x] + groups[y])
        groups.pop(y)
    lab = np.zeros(k, int)
    for g in groups:
        lab[g] = min(g)
    order = {v: i for i, v in enumerate(sorted(set(lab.tolist())))}
    return [order[v] for v in lab.tolist()]


def align_repeats(sections, S, n, max_shift=2, margin=0.02):
    """同じグループの回どうしで、頭をそろえて重ねたときにいちばん似るように区切りを動かす（±max_shift 小節）。
    戻り値: 新しい区切り [0, ..., n]。サビの3回目だけ1小節早く切れている、のようなずれを直す"""
    bounds = [s["start_bar"] for s in sections] + [sections[-1]["end_bar"]]
    groups = {}
    for i, s in enumerate(sections):
        groups.setdefault(s.get("gid"), []).append(i)
    new = list(bounds)
    for idx in groups.values():
        if len(idx) < 2:
            continue
        L = min(8, min(sections[i]["bars"] for i in idx))
        if L < 4:
            continue

        def score(start, j):
            vals = []
            for i in idx:
                if i == j:
                    continue
                a = bounds[i]
                m = min(L, n - start, n - a)
                if m >= 2:
                    vals.append(float(np.mean(S[np.arange(start, start + m), np.arange(a, a + m)])))
            return float(np.mean(vals)) if vals else -1.0
        for j in idx:
            if j == 0:
                continue
            st = bounds[j]
            base, best_d, best = score(st, j), 0, None
            for d in range(-max_shift, max_shift + 1):
                ns = st + d
                if d == 0 or ns <= bounds[j - 1] + 1 or ns >= bounds[j + 1] - 1 or ns + L > n:
                    continue
                v = score(ns, j)
                if best is None or v > best:
                    best, best_d = v, d
            if best is not None and best - base > margin:
                new[j] = st + best_d
    out = sorted(set(new))
    return out if out[0] == 0 and out[-1] == n else bounds


def group_letters(ids):
    return [chr(ord("A") + g) if g < 26 else f"Z{g}" for g in ids]


# ---------- 役割 ----------
def _col(F, names, name, a, b):
    if name not in names or F is None or len(F) == 0:
        return 0.0
    seg = F[a:max(a + 1, b), names.index(name)]
    return float(seg.mean()) if len(seg) else 0.0


def chorus_roles(sections, p, groups, loud, perc, energy, chorus_threshold):
    """サビ（と落ちサビ）を決める。戻り値: (役割の列（サビ以外は None）, サビか, サビのグループ)"""
    k = len(sections)
    gid = [s["gid"] for s in sections]
    # --- サビ: グループで平均した確率。少なくとも1グループ ---
    gp = {g: float(np.mean(p[idx])) for g, idx in groups.items()}

    def group_score(g):
        idx = groups[g]
        v = gp[g] + 0.1 * float(np.mean(energy[idx]))     # 同点ならエネルギーの大きい方（サビは一番盛り上がる）
        if len(idx) >= 2:
            v += 0.05            # 繰り返されるグループを少しだけ優先
        if idx == [0]:
            v -= 0.1             # 曲頭だけの区間はイントロのことが多い
        return v
    chorus_groups = {g for g in groups if gp[g] >= chorus_threshold and not (groups[g] == [0] and k > 2)}
    # サビへの助走（B メロ）: 毎回、別のサビのグループの直前に来て、次の区間の方がはっきり盛り上がる
    # （エネルギーもサビの確率も上がる）グループはサビにしない。サビの前半→後半は盛り上がりが同じくらいなので外れない
    for g in sorted(chorus_groups, key=lambda x: gp[x]):
        if len(chorus_groups) <= 1:
            break
        idx = groups[g]
        lead = [i for i in idx if i + 1 < k and gid[i + 1] in chorus_groups and gid[i + 1] != g
                and energy[i + 1] - energy[i] >= BUILD_ENERGY and p[i + 1] - p[i] >= BUILD_PROB]
        if len(lead) >= max(1, (len(idx) + 1) // 2):
            chorus_groups.discard(g)
    if not chorus_groups:
        chorus_groups = {max(groups, key=group_score)}
    is_ch = np.array([gid[i] in chorus_groups for i in range(k)])
    # サビのグループに入ったが、その区間だけサビの確率がグループ平均よりずっと低く、音も小さい区間（まとめ違い）は外す
    for g in chorus_groups:
        idx = groups[g]
        if len(idx) < 2:
            continue
        e_med = float(np.median(energy[idx]))
        for i in idx:
            if p[i] < OUTLIER_PROB * gp[g] and energy[i] < e_med - OUTLIER_ENERGY and p[i] < chorus_threshold:
                is_ch[i] = False
    # グループには入らなかったが、それだけで確率がとても高い区間（転調・アレンジ違いのラスサビ）
    for i in range(k):
        if not is_ch[i] and p[i] >= max(chorus_threshold + 0.2, 0.7):
            is_ch[i] = True

    roles = [None] * k
    ch_idx = np.flatnonzero(is_ch)
    for i in ch_idx:
        roles[i] = "chorus"
    # 落ちサビ: 他のサビより音量（またはエネルギー）とドラムがはっきり小さい回
    if len(ch_idx) >= 2:
        for i in ch_idx:
            others = [j for j in ch_idx if j != i]
            dl = loud[i] - np.median(loud[others])
            dp = perc[i] - np.median(perc[others])
            de = energy[i] - np.median(energy[others])
            if (dl < -0.25 and dp < -0.25) or (de < -0.3 and dp < -0.2):
                roles[i] = "chorus_drop"

    return roles, is_ch, chorus_groups


def assign_roles(sections, chorus_prob, F=None, names=(), chorus_threshold=0.5):
    """sections に group（グループ番号 gid）が付いている前提で role と label を付ける"""
    k = len(sections)
    if k == 0:
        return sections
    p = np.asarray(chorus_prob, float)
    gid = [s["gid"] for s in sections]
    groups = {}
    for i, g in enumerate(gid):
        groups.setdefault(g, []).append(i)
    vocal = np.array([_col(F, names, "vocal_lvl", s["start_bar"], s["end_bar"]) for s in sections])
    loud = np.array([_col(F, names, "loud_lvl", s["start_bar"], s["end_bar"]) for s in sections])
    perc = np.array([_col(F, names, "perc_lvl", s["start_bar"], s["end_bar"]) for s in sections])
    energy = np.array([s["energy"] for s in sections])

    roles, is_ch, chorus_groups = chorus_roles(sections, p, groups, loud, perc, energy, chorus_threshold)
    ch_idx = np.flatnonzero(is_ch)

    first_ch = int(ch_idx.min()) if len(ch_idx) else k
    # --- イントロ / アウトロ（位置） ---
    if not is_ch[0] and k > 1:
        roles[0] = "intro"
    if not is_ch[-1] and k > 2:
        last = sections[-1]
        if last["energy_slope"] < 0 or vocal[-1] < np.median(vocal) or last["bars"] <= 8 or energy[-1] < np.median(energy):
            roles[-1] = "outro"

    # --- B: サビの直前に来ることが多い、サビ以外のグループ ---
    # （後半に1回だけ出てサビにつながる区間は B ではなく Cメロ: 2回目のサビより後の1回きりの区間）
    second_ch = int(ch_idx[1]) if len(ch_idx) >= 2 else k
    pre_groups = set()
    for g, idx in groups.items():
        if g in chorus_groups:
            continue
        before = [i for i in idx if i + 1 < k and is_ch[i + 1]]
        if len(idx) == 1 and idx[0] > second_ch:
            continue
        if before and len(before) >= max(1, len(idx) / 2) and not (idx == [0]):
            pre_groups.add(g)
    # --- A: イントロのあと最初に出てくる、サビでも B でもないグループ ---
    verse_group = None
    for i in range(k):
        if roles[i] is None and gid[i] not in pre_groups:
            verse_group = gid[i]
            break
    # A と B が区別できない曲（A→サビ の繰り返しで B が無い）: 最初のサビ前に B しか無いなら、それは A
    if verse_group is None and pre_groups:
        first = min((i for i in range(k) if gid[i] in pre_groups), default=None)
        if first is not None and first < first_ch:
            only_pre_before = all(gid[i] in pre_groups or roles[i] is not None for i in range(first_ch))
            n_before = sum(1 for i in range(first_ch) if roles[i] is None)
            if only_pre_before and n_before <= 1:
                verse_group = gid[first]
                pre_groups.discard(verse_group)

    vmed = float(np.median(vocal))
    for i in range(k):
        if roles[i] is not None:
            continue
        g = gid[i]
        if g in pre_groups:
            roles[i] = "prechorus"
        elif g == verse_group:
            roles[i] = "verse"
        elif i > second_ch and len(groups[g]) == 1 and vocal[i] >= vmed - 0.15:
            roles[i] = "bridge"
        elif 0 < i < k - 1 and vocal[i] < vmed - 0.2 and i > first_ch:
            roles[i] = "interlude"
        elif i < first_ch:
            roles[i] = "verse"
        elif len(groups[g]) == 1 and i > first_ch and vocal[i] >= vmed - 0.15:
            roles[i] = "bridge"
        else:
            roles[i] = "verse"
    for s, r, pr in zip(sections, roles, p):
        s["role"] = r
        s["label"] = ROLE_JA[r]
        s["chorus_prob"] = round(float(pr), 3)
    return sections


def _levels(sections, F, names):
    return (np.array([_col(F, names, n, s["start_bar"], s["end_bar"]) for s in sections]) for n in ("loud_lvl", "perc_lvl"))


def apply_role_model(sections, prob, F, names, model, chorus_threshold=0.5):
    """役割のモデル（role_model）で役割を決める（同じグループでそろえる）。
    サビかどうかはサビの判定（グループ単位・少なくとも1つ）で決め、それ以外の役割をモデルで決める"""
    from . import role_model as rm
    P = rm.predict(model, rm.features(sections, prob, F, names))
    fixed = None
    if model.get("chorus_from", "chorus_model") == "chorus_model":
        groups = {}
        for i, s in enumerate(sections):
            groups.setdefault(s["gid"], []).append(i)
        loud, perc = _levels(sections, F, names)
        fixed, _, _ = chorus_roles(sections, np.asarray(prob, float), groups, loud, perc,
                                   np.array([s["energy"] for s in sections]), chorus_threshold)
    roles = rm.decide(sections, P, share=model.get("share", 1.0), fixed=fixed)
    for s, r, pr, row in zip(sections, roles, prob, P):
        s["role"] = r
        s["label"] = ROLE_JA[r]
        s["chorus_prob"] = round(float(pr), 3)
        s["role_prob"] = round(float(row[rm.ROLES.index(r)]), 3)
    return sections


def label_sections(sections, S, chorus_prob_fn, F=None, names=(), threshold=GROUP_THRESHOLD, chorus_threshold=0.5,
                   role_model=None):
    """グループ分け → サビの確率 → 役割。chorus_prob_fn(sections) は group 付きの区間から確率を返す関数。
    role_model があれば役割はそれで（無ければ音楽の型のルールで）決める"""
    if not sections:
        return sections
    R = relative(section_similarity(sections, S))
    ids = cluster(R, threshold)
    letters = group_letters(ids)
    for s, g, L in zip(sections, ids, letters):
        s["gid"], s["group"] = g, L
    # 同じグループの区間どうしの近さ（画面で「同じ部分」と表示する根拠）
    for i, s in enumerate(sections):
        same = [j for j in range(len(sections)) if ids[j] == ids[i] and j != i]
        s["group_similarity"] = round(float(np.mean(R[i, same])), 3) if same else None
    prob = chorus_prob_fn(sections)
    if role_model is not None:
        apply_role_model(sections, prob, F, names, role_model, chorus_threshold)
    else:
        assign_roles(sections, prob, F, names, chorus_threshold)
    add_role_confidence(sections, prob)
    return sections


def add_role_confidence(sections, prob):
    """役割の確かさ（0〜1）。つなぎ目の「サビ頭から入る」などの好みを、自信のない判定では割り引くのに使う。
    サビ: そのグループのサビの確率の平均（0.5 以上なら 1）。ほか: 役割のモデルの確率（ルールなら 0.6）"""
    p = np.asarray(prob, float)
    groups = {}
    for i, s in enumerate(sections):
        groups.setdefault(s.get("gid"), []).append(i)
    for i, s in enumerate(sections):
        if s["role"] in ("chorus", "chorus_drop"):
            v = max(float(np.mean(p[groups[s.get("gid")]])), float(p[i]))
            s["role_conf"] = round(min(1.0, v / 0.5), 3)
        else:
            s["role_conf"] = round(float(s.get("role_prob", 0.6)), 3)
    return sections
