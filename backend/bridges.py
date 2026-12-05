"""ジャンルをまたぐ「ブリッジ」（仕様書 7A 章）。

ジャンルが違っても何かが共通していればつなげる。ここでは
  - テンポの近さ（半分・倍も同じとみなす）
  - キーの相性（Camelot）
  - ノリの近さ（1小節を16分音符16か所に分けた、キックと全体の打撃の型。4つ打ちどうし・8ビートどうしは近い）
を合わせた点数で、別のジャンルの曲を並べる（候補）。最終判断は人。試聴して良ければ「橋」として登録する（評価 1〜5）。

  候補 → 試聴 → 登録（評価）  登録した橋はいつも候補の一番上に出て、つなぎ位置も登録したものを使う
  評価が 3 件以上たまると、「どの共通点が効くか」（テンポ・キー・ノリの重み）を評価から学び直す
  セットを組む: 「ジャンルAのブロック → 橋 → ジャンルBのブロック …」の形に並べる（build_set）

ジャンルの決め方（強い順）: 画面で付けたジャンル（genre_overrides）→ チームのシート（team_songs.csv の ジャンル1〜3）
→ 取り込んだときの DB の genre。ジャンルは自由に書ける（J-pop・Rock・アイドル など）。
"""
import csv
import json

import numpy as np

from .analysis.key import camelot_distance
from .analysis.rhythm import groove_name
from .db import connect, now
from .library import load_analysis
from .sheet import SHEET_DIR

W_TEMPO, W_KEY, W_GROOVE = 0.35, 0.25, 0.40
DEFAULT_W = {"tempo": W_TEMPO, "key": W_KEY, "groove": W_GROOVE}
MIN_RATED = 3            # これだけ評価がたまったら重みを学び直す
SHORTLIST = 12           # セットを組むとき、ブロックの中で詳しく比べる候補の数
PRIOR = 3.0              # 学ぶときに、元の重みをどれだけ信じるか（評価 3 件ぶん）

_OVERRIDES = """CREATE TABLE IF NOT EXISTS genre_overrides(   -- 画面で付けたジャンル（いちばん強い）
  track_id INTEGER PRIMARY KEY,
  genres TEXT NOT NULL
)"""


def _con(con=None):
    con = con or connect()
    con.execute(_OVERRIDES)
    return con


# ---------------------------------------------------------------- ジャンル
def genres_by_title():
    p = SHEET_DIR / "team_songs.csv"
    out = {}
    if p.exists():
        rows = list(csv.reader(p.read_text(encoding="utf-8-sig").splitlines()))
        for r in rows[1:]:
            if r and r[0].strip():
                out[r[0].strip()] = {g.strip() for g in r[1:4] if g.strip()}
    return out


def split_genres(text):
    items = text if isinstance(text, (list, tuple, set)) else str(text or "").replace("、", ",").split(",")
    out = []
    for g in items:
        g = str(g).strip()
        if g and g not in out:
            out.append(g)
    return out


def track_genres(con=None):
    """{track_id: {"genres": set, "from": "screen"|"sheet"|"db"|None}}"""
    con = _con(con)
    sheet = genres_by_title()
    ov = {r[0]: r[1] for r in con.execute("SELECT track_id, genres FROM genre_overrides")}
    out = {}
    for r in con.execute("SELECT id, title, genre FROM tracks"):
        if r["id"] in ov:
            out[r["id"]] = {"genres": set(split_genres(ov[r["id"]])), "from": "screen"}
        elif sheet.get(r["title"]):
            out[r["id"]] = {"genres": set(sheet[r["title"]]), "from": "sheet"}
        else:
            g = set(split_genres(r["genre"]))
            out[r["id"]] = {"genres": g, "from": "db" if g else None}
    return out


def set_genres(track_id, genres, con=None):
    """画面でジャンルを付ける（空にすると、シート・取り込み時のジャンルに戻す）"""
    con = _con(con)
    if con.execute("SELECT 1 FROM tracks WHERE id=?", (int(track_id),)).fetchone() is None:
        raise KeyError(f"曲が見つかりません: {track_id}")
    gs = split_genres(genres)
    if any(len(g) > 30 for g in gs):
        raise ValueError("ジャンル名が長すぎます（30 文字まで）")
    if gs:
        con.execute("INSERT OR REPLACE INTO genre_overrides(track_id, genres) VALUES(?,?)", (int(track_id), ",".join(gs)))
    else:
        con.execute("DELETE FROM genre_overrides WHERE track_id=?", (int(track_id),))
    con.commit()
    return track_genres(con)[int(track_id)]


def genre_counts(con=None):
    """[(ジャンル, 解析済みの曲数)]（多い順）"""
    con = _con(con)
    tg = track_genres(con)
    ok = {r[0] for r in con.execute("SELECT id FROM tracks WHERE analyzed_at IS NOT NULL")}
    c = {}
    for tid, v in tg.items():
        if tid in ok:
            for g in v["genres"]:
                c[g] = c.get(g, 0) + 1
    return sorted(c.items(), key=lambda x: (-x[1], x[0]))


# ---------------------------------------------------------------- 2曲の共通点
def tempo_score(a, b):
    r = max(a, b) / min(a, b)
    d = min(abs(np.log2(r)), abs(np.log2(r) - 1))          # 倍テンポも同じ
    return float(max(0.0, 1 - d / np.log2(1.08)))          # ±8% で 0


def key_score(ca, cb):
    d = camelot_distance(ca, cb)
    return {0: 1.0, 1: 0.8, 2: 0.4}.get(d, 0.0)


def groove_sim(ga, gb):
    if not ga or not gb:
        return None
    va = np.concatenate([ga["low"], 0.5 * np.asarray(ga["full"])])
    vb = np.concatenate([gb["low"], 0.5 * np.asarray(gb["full"])])
    va, vb = va - va.mean(), vb - vb.mean()
    return float((va @ vb / (np.linalg.norm(va) * np.linalg.norm(vb) + 1e-9) + 1) / 2)


def pair_features(a, b):
    """解析結果 a・b → {"tempo","key","groove"(None あり)}"""
    return {"tempo": tempo_score(a["tempo"]["bpm"], b["tempo"]["bpm"]),
            "key": key_score(a["key"]["camelot"], b["key"]["camelot"]),
            "groove": groove_sim(a["tempo"].get("groove"), b["tempo"].get("groove"))}


def kinds_of(f):
    """共通点の種類（仕様書 7A 章の表の、テンポ共通・キー共通・リズムの接点）"""
    out = []
    if f["tempo"] >= 0.7:
        out.append("tempo")
    if f["key"] >= 0.8:
        out.append("key")
    if f["groove"] is not None and f["groove"] >= 0.85:
        out.append("groove")
    return out


def score(f, w=None):
    w = w or DEFAULT_W
    g = f["groove"] if f["groove"] is not None else 0.5
    return w["tempo"] * f["tempo"] + w["key"] * f["key"] + w["groove"] * g


def _why(f, a, b):
    na, nb = groove_name(a["tempo"].get("groove")), groove_name(b["tempo"].get("groove"))
    why = []
    if f["tempo"] >= 0.7:
        why.append(f"テンポが近い（{a['tempo']['bpm']:.0f}→{b['tempo']['bpm']:.0f}）")
    if f["key"] >= 0.8:
        why.append(f"キーの相性◎（{a['key']['camelot']}→{b['key']['camelot']}）")
    if f["groove"] is not None and f["groove"] >= 0.85:
        why.append(f"ノリが近い（{nb}どうし）" if na == nb and nb else f"ノリが近い（{round(f['groove'] * 100)}%）")
    return why


# ---------------------------------------------------------------- 評価から学ぶ
def model(con=None):
    """登録した橋の評価（1〜5）から、テンポ・キー・ノリの重みを学び直す。
    評価を 0〜1 にして「重み × 手がかり」で当てる最小二乗。元の重みに PRIOR 件ぶん引き寄せる（少ない評価で暴れない）。
    戻り値: {"weights": {...}, "n_rated": 件数, "source": "learned"|"default"}"""
    con = _con(con)
    X, y = [], []
    for r in con.execute("SELECT rating, features FROM bridges WHERE rating IS NOT NULL AND features IS NOT NULL"):
        try:
            f = json.loads(r["features"])
        except ValueError:
            continue
        X.append([f["tempo"], f["key"], f["groove"] if f.get("groove") is not None else 0.5])
        y.append((int(r["rating"]) - 1) / 4)
    if len(y) < MIN_RATED:
        return {"weights": dict(DEFAULT_W), "n_rated": len(y), "source": "default"}
    X, y = np.asarray(X), np.asarray(y)
    w0 = np.array([W_TEMPO, W_KEY, W_GROOVE])
    # min |Xw - y|^2 + PRIOR |w - w0|^2
    w = np.linalg.solve(X.T @ X + PRIOR * np.eye(3), X.T @ y + PRIOR * w0)
    w = np.clip(w, 0.05, None)
    w = w / w.sum()
    return {"weights": {"tempo": round(float(w[0]), 3), "key": round(float(w[1]), 3), "groove": round(float(w[2]), 3)},
            "n_rated": len(y), "source": "learned"}


# ---------------------------------------------------------------- 登録した橋
def _row(r):
    d = dict(r)
    d["kinds"] = [k for k in (d["kinds"] or "").split(",") if k]
    d["features"] = json.loads(d["features"]) if d.get("features") else None
    return d


def list_bridges(con=None, track_id=None):
    con = _con(con)
    q, args = "SELECT * FROM bridges", ()
    if track_id is not None:
        q, args = q + " WHERE from_id=? OR to_id=?", (int(track_id), int(track_id))
    tg = track_genres(con)
    out = []
    for r in con.execute(q + " ORDER BY COALESCE(rating, 0) DESC, id DESC", args):
        d = _row(r)
        d["from_genres"] = sorted(tg.get(d["from_id"], {}).get("genres", ()))
        d["to_genres"] = sorted(tg.get(d["to_id"], {}).get("genres", ()))
        out.append(d)
    return out


def register(from_id, to_id, out_sec=None, in_sec=None, rating=None, memo="", source="manual", con=None):
    """2曲を橋として登録する（同じ組はあとから上書き）。手がかりと共通点はここで計算して残す（学習用）"""
    con = _con(con)
    from_id, to_id = int(from_id), int(to_id)
    if from_id == to_id:
        raise ValueError("同じ曲どうしは橋にできません")
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM tracks WHERE id IN (?,?)", (from_id, to_id))}
    if len(titles) < 2:
        raise KeyError("曲が見つかりません")
    if rating is not None and not 1 <= int(rating) <= 5:
        raise ValueError("評価は 1〜5 です")
    a, b = load_analysis(from_id), load_analysis(to_id)
    f = pair_features(a, b) if a and b else None
    con.execute("""INSERT INTO bridges(from_id, to_id, from_title, to_title, out_sec, in_sec, kinds, rating, memo, source,
                                       features, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(from_id, to_id) DO UPDATE SET out_sec=excluded.out_sec, in_sec=excluded.in_sec,
                     kinds=excluded.kinds, rating=excluded.rating, memo=excluded.memo, source=excluded.source,
                     features=excluded.features, from_title=excluded.from_title, to_title=excluded.to_title""",
                (from_id, to_id, titles[from_id], titles[to_id],
                 None if out_sec is None else float(out_sec), None if in_sec is None else float(in_sec),
                 ",".join(kinds_of(f)) if f else "", None if rating is None else int(rating), memo or "",
                 source if source in ("auto", "manual") else "manual",
                 json.dumps({k: (None if v is None else round(v, 4)) for k, v in f.items()}) if f else None, now()))
    con.commit()
    return _row(con.execute("SELECT * FROM bridges WHERE from_id=? AND to_id=?", (from_id, to_id)).fetchone())


def delete(bridge_id, con=None):
    con = _con(con)
    n = con.execute("DELETE FROM bridges WHERE id=?", (int(bridge_id),)).rowcount
    con.commit()
    if not n:
        raise KeyError(f"橋が見つかりません: {bridge_id}")


def links_for(track_ids, con=None):
    """曲順 track_ids のうち、登録した橋でつなぎ位置まで決めてある所 → {(i, i+1): {"out","in","kind"}}（mixplan 用）"""
    con = _con(con)
    ids = [int(t) for t in track_ids]
    out = {}
    for i in range(len(ids) - 1):
        r = con.execute("SELECT out_sec, in_sec FROM bridges WHERE from_id=? AND to_id=?", (ids[i], ids[i + 1])).fetchone()
        if r and r["out_sec"] is not None and r["in_sec"] is not None:
            out[(i, i + 1)] = {"out": r["out_sec"], "in": r["in_sec"], "kind": "登録した橋", "why": "ブリッジとして登録"}
    return out


# ---------------------------------------------------------------- 候補
def bridges(track_id, limit=10, con=None, same_genre=False, to_genre=None):
    """track_id の曲から、別ジャンルの曲へのブリッジ候補（登録した橋が先、あとは点数の高い順）。
    to_genre: そのジャンルの曲だけ"""
    con = _con(con)
    rows = {r["id"]: r for r in con.execute("SELECT id, title FROM tracks WHERE analyzed_at IS NOT NULL")}
    if int(track_id) not in rows:
        raise KeyError(f"曲が見つからないか未解析です: {track_id}")
    tg = track_genres(con)
    m = model(con)
    reg = {r["to_id"]: r for r in list_bridges(con) if r["from_id"] == int(track_id)}

    def genres(i):
        return tg.get(i, {}).get("genres", set())
    a_row = rows[int(track_id)]
    a = load_analysis(a_row["id"])
    if a is None:
        raise KeyError(f"解析結果がありません: {track_id}")
    ga = genres(a_row["id"])
    out = []
    for bid, r in rows.items():
        if bid == a_row["id"]:
            continue
        gb = genres(bid)
        if to_genre and to_genre not in gb:
            continue
        if not same_genre and not to_genre and bid not in reg and gb and ga and gb <= ga:   # 新しいジャンルが無い曲は除く
            continue
        b = load_analysis(bid)
        if b is None:
            continue
        f = pair_features(a, b)
        rg = reg.get(bid)
        out.append({"id": bid, "title": r["title"], "genres": sorted(gb), "new_genres": sorted(gb - ga),
                    "score": round(score(f, m["weights"]), 3), "tempo": round(f["tempo"], 3), "key": f["key"],
                    "groove": None if f["groove"] is None else round(f["groove"], 3),
                    "groove_name": groove_name(b["tempo"].get("groove")), "kinds": kinds_of(f), "why": _why(f, a, b),
                    "registered": None if rg is None else {"id": rg["id"], "rating": rg["rating"], "memo": rg["memo"],
                                                            "out": rg["out_sec"], "in": rg["in_sec"]}})
    out.sort(key=lambda x: (x["registered"] is None, -((x["registered"] or {}).get("rating") or 0), -x["score"]))
    return {"from": {"id": a_row["id"], "title": a_row["title"], "genres": sorted(ga),
                     "groove_name": groove_name(a["tempo"].get("groove"))},
            "items": out[:limit], "total": len(out), "model": m}


# ---------------------------------------------------------------- セットを組む
def build_set(blocks, start=None, con=None, pair_score=None):
    """blocks: [{"genre": "J-pop", "n": 4}, {"genre": "Rock", "n": 3}, ...]
    「ジャンルAのブロック → 橋 → ジャンルBのブロック …」の曲順を作る。
      1. ブロックの境目ごとに橋（A の曲 → B の曲）を先に決める。登録した橋（評価の高い順・評価 2 以上）があればそれ、
         無ければ候補の1位
      2. ブロックの中は、入口（前の橋の入る曲 or start）から出口（次の橋の出る曲）まで、つながりやすい曲を順に選ぶ
    pair_score(a_id, b_id) → ブロックの中のつながりやすさ（既定: mixplan のつなぎ候補の最高点）
    戻り値: {"songs": [{"id","title","genres","block","role"}], "bridges": [...], "warnings": [...]}"""
    con = _con(con)
    if not blocks:
        raise ValueError("ブロックを1つ以上指定してください")
    blocks = [{"genre": str(b["genre"]), "n": int(b.get("n", 3))} for b in blocks]
    if any(b["n"] < 1 or b["n"] > 30 for b in blocks):
        raise ValueError("ブロックの曲数は 1〜30 曲にしてください")
    if any(b["n"] < 2 for b in blocks[1:-1]):
        raise ValueError("間のブロックは 2 曲以上にしてください（橋の入る曲と出る曲が別になるように）")
    if any(blocks[i]["genre"] == blocks[i + 1]["genre"] for i in range(len(blocks) - 1)):
        raise ValueError("となりのブロックは、別のジャンルにしてください")
    tg = track_genres(con)
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM tracks WHERE analyzed_at IS NOT NULL")}
    ana = {i: a for i in titles if (a := load_analysis(i))}
    pools = [[i for i in ana if b["genre"] in tg.get(i, {}).get("genres", set())] for b in blocks]
    for b, p in zip(blocks, pools):
        if not p:
            raise ValueError(f"「{b['genre']}」の曲がありません（ジャンルをまたぐ画面で、曲にジャンルを付けてください）")
    if start is not None:
        start = int(start)
        if start not in pools[0]:
            raise ValueError("最初の曲が、最初のブロックのジャンルではありません")
    m = model(con)
    reg = list_bridges(con)
    pair_score = pair_score or _link_scorer(con)
    used = {start} if start is not None else set()
    warnings = []

    def shortlist(cur, rest, k=SHORTLIST):
        """重い計算（つなぎ候補）の前に、テンポ・キー・ノリの軽い点数で候補をしぼる"""
        if cur is None or len(rest) <= k:
            return rest
        return sorted(rest, key=lambda x: -score(pair_features(ana[cur], ana[x])))[:k]

    # 1. 橋を先に決める
    chosen = []
    for i in range(len(blocks) - 1):
        A, B = pools[i], pools[i + 1]
        entry = chosen[-1]["to_id"] if chosen else start
        must_from = entry if blocks[i]["n"] == 1 and entry is not None else None   # 1曲だけのブロック: 入口の曲がそのまま出口

        def ok(a, b):
            if b in used or a == b:
                return False
            return a == must_from if must_from is not None else (a not in used and a != entry)
        best = None
        for r in reg:
            if (r["rating"] or 0) >= 2 and r["from_id"] in A and r["to_id"] in B and r["from_id"] in ana \
                    and r["to_id"] in ana and ok(r["from_id"], r["to_id"]):
                best = {"from_id": r["from_id"], "to_id": r["to_id"], "registered": True, "rating": r["rating"],
                        "memo": r["memo"], "kinds": r["kinds"]}
                break
        if best is None:
            top = None
            for a in A:
                for b in B:
                    if ok(a, b):
                        s = score(pair_features(ana[a], ana[b]), m["weights"])
                        if top is None or s > top[0]:
                            top = (s, a, b)
            if top is None:
                raise ValueError(f"「{blocks[i]['genre']}」→「{blocks[i + 1]['genre']}」の橋にできる曲の組がありません")
            s, a, b = top
            best = {"from_id": a, "to_id": b, "registered": False, "rating": None, "memo": "",
                    "kinds": kinds_of(pair_features(ana[a], ana[b])), "score": round(s, 3)}
            warnings.append(f"「{blocks[i]['genre']}」→「{blocks[i + 1]['genre']}」は登録した橋が無いので、"
                            f"候補の1位（{titles[a]} → {titles[b]}）を使いました")
        best["why"] = _why(pair_features(ana[best["from_id"]], ana[best["to_id"]]), ana[best["from_id"]], ana[best["to_id"]])
        best["from_title"], best["to_title"] = titles[best["from_id"]], titles[best["to_id"]]
        used |= {best["from_id"], best["to_id"]}
        chosen.append(best)

    # 2. ブロックの中を埋める
    order = []
    for i, b in enumerate(blocks):
        first = chosen[i - 1]["to_id"] if i > 0 else start
        last = chosen[i]["from_id"] if i < len(blocks) - 1 else None
        if last is not None and last == first:
            last = None                      # 1曲だけのブロック（入口＝出口）
        seq = [first] if first is not None else []
        n_mid = b["n"] - len(seq) - (1 if last is not None else 0)
        rest = [x for x in pools[i] if x not in used]
        if not seq and n_mid > 0 and rest:
            # 入口が決まっていない最初のブロック: 出口へつながりやすい曲から始める
            head = max(shortlist(last, rest), key=lambda x: pair_score(x, last) if last is not None else 0)
            seq.append(head)
            used.add(head)
            rest.remove(head)
            n_mid -= 1
        while n_mid > 0 and rest:
            cur = seq[-1]
            # 最後の1曲は、出口へのつながりやすさも見る
            nxt = max(shortlist(cur, rest), key=lambda x: pair_score(cur, x) + (pair_score(x, last) if n_mid == 1 and last is not None else 0))
            seq.append(nxt)
            used.add(nxt)
            rest.remove(nxt)
            n_mid -= 1
        if n_mid > 0:
            warnings.append(f"「{b['genre']}」の曲が足りないので、{b['n'] - n_mid} 曲にしました")
        if last is not None:
            seq.append(last)
        for k, tid in enumerate(seq):
            role = "bridge_in" if i > 0 and k == 0 else ""
            if i < len(blocks) - 1 and k == len(seq) - 1:
                role = "bridge_out" if not role else "bridge_both"
            if i == 0 and k == 0 and start is not None and not role:
                role = "start"
            order.append({"id": tid, "title": titles[tid], "genres": sorted(tg.get(tid, {}).get("genres", ())),
                          "block": i, "role": role})
    for br in chosen:
        br["at"] = next(k for k, s in enumerate(order) if s["id"] == br["from_id"])
    return {"songs": order, "bridges": chosen, "blocks": blocks, "warnings": warnings, "model": m}


def _link_scorer(con):
    """ブロックの中のつながりやすさ: mixplan のつなぎ候補の最高点（学習した重みを使う）。計算したものは覚えておく"""
    from .mixplan import candidate_links
    from .recommend import library
    songs, _ = library(con)
    memo = {}

    def f(a, b):
        if a is None or b is None or a not in songs or b not in songs:
            return 0.0
        if (a, b) not in memo:
            memo[(a, b)] = max((link.score for link in candidate_links(songs[a], songs[b])), default=0.0)
        return memo[(a, b)]
    return f
