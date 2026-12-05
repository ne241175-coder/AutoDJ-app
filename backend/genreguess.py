"""曲を追加するときの、ジャンルのおすすめ。決めるのは人（画面で選ぶ）。選んだものは「画面で付けたジャンル」になる。

おすすめは、確かなものから順に並べる。
  1. 曲の情報   ファイルに埋め込まれたジャンル（ID3 など）・Apple Music のジャンル。
                ライブラリにあるジャンル名に寄せる（"J-Pop" → "J-pop"、"Hip-Hop/Rap" → "HipHop" など）
  2. 同じアーティスト  ライブラリの、同じアーティストの曲に付いているジャンル
  3. よく使うジャンル と 音の似ている曲（解析のあと）
     音の指紋 = 音色（小節ごとの MFCC の平均とばらつき）・音の成分（打楽器・低音・ボーカル/高音/重低音）・
                ノリ（16分音符の打撃の型）・テンポ（倍/半分はそろえる）・長調/短調
     「ジャンルの曲の多さ」と「そのジャンルでいちばん似ている2曲の近さ」を合わせて並べる。

作者たちの 100 曲で答え合わせ（1曲ずつ隠して当てる。J-pop 以外のジャンルも付いた 40 曲。evaluate()）:
  平均逆順位 / 上位3つに正解   よく使う順だけ 0.36 / 23曲   ＋音の近さ 0.38 / 28曲   ＋同じアーティスト 0.40 / 25曲
                                 ＋両方（いまの並べ方） 0.41 / 29曲
  （音の近さだけで並べると、よく使う順より少し悪い 0.35。アイドル・J-pop のように「誰の曲か」で決まるジャンルが多いため。
    Rock・Jazz・EDM のように音で分かれるジャンルが多いライブラリでは、音の近さがもっと効くはず）
"""
import re

import numpy as np

from .library import load_analysis

# 曲の情報のジャンル名 → よく使う書き方（ライブラリに同じジャンルがあればそちらの書き方を使う）
ALIASES = {
    "jpop": "J-pop", "jポップ": "J-pop", "japanesepop": "J-pop",
    "jrock": "J-Rock", "japaneserock": "J-Rock",
    "kpop": "Kpop", "hiphop": "HipHop", "hiphoprap": "HipHop", "rap": "HipHop", "jhiphop": "HipHop",
    "electronic": "Electro", "electronica": "Electro", "electro": "Electro",
    "dance": "EDM", "edm": "EDM", "house": "EDM", "techno": "EDM",
    "rnbsoul": "R&B", "rb": "R&B", "rnb": "R&B", "soul": "R&B",
    "anime": "アニメ", "アニメ": "アニメ", "idol": "アイドル", "アイドル": "アイドル",
    "rock": "Rock", "alternative": "Rock", "metal": "メタル", "hardrock": "Rock",
    "jazz": "Jazz", "funk": "Funk", "fusion": "Fusion", "classical": "Classic", "classic": "Classic",
    "pop": "Pop", "reggae": "Reggae", "citypop": "シティポップ", "シティポップ": "シティポップ",
}
BLOCK_W = {"timbre": 1.0, "texture": 0.8, "groove": 0.6, "tempo": 0.35, "mode": 0.3}
TOP_PER_GENRE = 3        # ジャンルごとに、いちばん似ている何曲で比べるか
MIN_LABELED = 4          # ジャンルの付いた曲がこれより少なければ、音からはすすめない


def _key(name):
    return re.sub(r"[\s\-_/&・.]+", "", str(name or "").lower())


def from_tag(tag, known=()):
    """曲の情報のジャンル（"J-Pop" / "Hip-Hop/Rap; Pop" など）→ ジャンル名のリスト（ライブラリの書き方に寄せる）"""
    known_by_key = {_key(g): g for g in known}
    out = []
    for part in re.split(r"[;,/|]|、", str(tag or "")):
        part = part.strip()
        if not part or len(part) > 30 or part.isdigit():       # ID3v1 の番号だけのものは使わない
            continue
        k = _key(part)
        name = known_by_key.get(k) or ALIASES.get(k)
        if name and _key(name) in known_by_key:
            name = known_by_key[_key(name)]
        name = name or part
        if name not in out:
            out.append(name)
    # "Hip-Hop/Rap" のように1つのジャンルを / で書いたものは、まとめて読んだ方が合う
    whole = ALIASES.get(_key(tag))
    if whole:
        whole = known_by_key.get(_key(whole), whole)
        out = [whole] + [g for g in out if g != whole and _key(g) not in ("rap", "hiphop")]
    return out[:3]


# ---------------------------------------------------------------- 音の指紋
def fingerprint(a):
    """解析結果 → {ブロック名: ベクトル}（無ければ None）"""
    try:
        bd = a["structure"]["bar_data"]
        mf = np.asarray(bd["mfcc"], float)
        if mf.ndim != 2 or len(mf) < 4:
            return None
        rms = np.asarray(bd["rms"], float)
        low = np.asarray(bd["low"], float)
        perc = np.asarray(bd["perc"], float)
        # 小節 × 4拍 × 帯域 など。小節と拍で平均して、帯域ごとの量にする
        part = {k: np.asarray(bd[k], float).reshape(len(mf), -1, np.asarray(bd[k][0], float).shape[-1] if np.ndim(bd[k][0]) else 1)
                .mean(axis=(0, 1)) for k in ("vocal4", "treble4", "sbass4")}
        bpm = float(a["tempo"]["bpm"])
        while bpm >= 140:          # 倍・半分はそろえる（70〜140 にたたむ）
            bpm /= 2
        while bpm < 70:
            bpm *= 2
        g = a["tempo"].get("groove") or {}
        groove = np.concatenate([np.asarray(g.get("low") or np.zeros(16), float), 0.5 * np.asarray(g.get("full") or np.zeros(16), float)])
        return {
            "timbre": np.concatenate([mf.mean(axis=0), mf.std(axis=0)]),
            "texture": np.concatenate([[perc.mean(), perc.std(), (low - rms).mean(), rms.std()],
                                       part["vocal4"], part["treble4"], part["sbass4"]]),
            "groove": groove - groove.mean(),
            "tempo": np.array([np.log2(bpm)]),
            "mode": np.array([1.0 if a["key"].get("mode") == "major" else 0.0]),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _matrix(fps):
    """{id: 指紋} → (ids, 行列)。ブロックごとに標準化して、重みを掛けてつなぐ"""
    ids = list(fps)
    cols = []
    for b, w in BLOCK_W.items():
        X = np.stack([fps[i][b] for i in ids])
        X = (X - X.mean(axis=0)) / (X.std(axis=0) + 1e-6)
        X = X / np.sqrt(X.shape[1])                # 次元の多いブロックが勝ちすぎないように
        cols.append(w * X)
    M = np.concatenate(cols, axis=1)
    M = M / (np.linalg.norm(M, axis=1, keepdims=True) + 1e-9)
    return ids, M


_cache = {"key": None, "fps": {}}


def _fingerprints(con):
    rows = con.execute("SELECT id, analyzed_at FROM tracks WHERE analyzed_at IS NOT NULL").fetchall()
    key = tuple((r["id"], r["analyzed_at"]) for r in rows)
    if _cache["key"] != key:
        fps = {}
        for r in rows:
            fp = fingerprint(load_analysis(r["id"]) or {})
            if fp is not None:
                fps[r["id"]] = fp
        _cache.update(key=key, fps=fps)
    return _cache["fps"]


def from_sound(track_id, con, labels=None, limit=3):
    """音の似ている曲から → [{"genre", "sim"(-1〜1), "examples": [曲名…]}]（似ている順）。
    labels: {track_id: set(ジャンル)}（既定: いま付いているジャンル。この曲自身は使わない）"""
    from .bridges import track_genres
    track_id = int(track_id)
    fps = _fingerprints(con)
    if track_id not in fps:
        return []
    if labels is None:
        labels = {i: v["genres"] for i, v in track_genres(con).items() if v["genres"]}
    labeled = [i for i in fps if i != track_id and labels.get(i)]
    if len(labeled) < MIN_LABELED or len({g for i in labeled for g in labels[i]}) < 2:
        return []
    ids, M = _matrix({i: fps[i] for i in labeled + [track_id]})
    sims = M[:-1] @ M[-1]                           # この曲と、ジャンルの付いた曲の近さ（-1〜1）
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM tracks")}
    by_genre = {}
    for i, s in zip(ids[:-1], sims):
        for g in labels[i]:
            by_genre.setdefault(g, []).append((float(s), i))
    out = []
    for g, lst in by_genre.items():
        lst.sort(reverse=True)
        top = lst[:TOP_PER_GENRE]
        out.append({"genre": g, "sim": round(float(np.mean([s for s, _ in top])), 3),
                    "examples": [titles.get(i, "") for _, i in top[:2]]})
    out.sort(key=lambda x: -x["sim"])
    return out[:limit]


def artist_of(row):
    """アーティスト名（小文字）。無ければ「曲名/アーティスト」の形の曲名から"""
    a = (row["artist"] or "").strip()
    if not a and "/" in (row["title"] or ""):
        a = row["title"].rsplit("/", 1)[1]
    return a.strip().lower()


def rank(track_id, con, labels, rows=None, tag=None, artist=None, use_sound=True):
    """おすすめの順に → [{"genre", "from": "tag"|"artist"|"sound"|"common", "why", "examples"}]"""
    from collections import Counter
    rows = rows or {r["id"]: r for r in con.execute("SELECT id, title, artist FROM tracks")}
    others = {i: g for i, g in labels.items() if i != track_id}
    cnt = Counter(g for gs in others.values() for g in gs)
    n = max(1, len(others))
    out, seen = [], set()

    def add(g, frm, why, ex=None):
        if g not in seen:
            seen.add(g)
            out.append({"genre": g, "from": frm, "why": why, "examples": ex or []})
    for g in from_tag(tag, list(cnt)) if tag else []:
        add(g, "tag", "曲の情報")
    me = (artist or "").strip().lower() or (artist_of(rows[track_id]) if track_id in rows else "")
    if me:
        same = Counter(g for i, gs in others.items() if i in rows and artist_of(rows[i]) == me for g in gs)
        # 同点なら、よく使うジャンルを先に（毎回同じ順にする）
        for g, c in sorted(same.items(), key=lambda x: (-x[1], -cnt[x[0]], x[0])):
            add(g, "artist", f"同じアーティストの曲（{c}曲）")
    snd = {x["genre"]: x for x in (from_sound(track_id, con, labels=labels, limit=50) if use_sound and track_id is not None else [])}
    # よく使う順 × 音の近さ（答え合わせで、どちらか片方より悪くならなかった組み合わせ）
    sc = {g: np.log(cnt[g] / n) + (snd[g]["sim"] / SOUND_T if g in snd else -1 / SOUND_T) * (1 if snd else 0) for g in cnt}
    for g in sorted(sc, key=lambda x: (-sc[x], -cnt[x], x)):
        if g in snd:
            add(g, "sound", "音が似ている曲", snd[g]["examples"])
        else:
            add(g, "common", f"よく使うジャンル（{cnt[g]}曲）")
    return out


SOUND_T = 0.2            # 音の近さを、よく使う順にどれだけ効かせるか（小さいほど音が強い）


def suggest(track_id=None, con=None, tag=None, artist=None, limit=6):
    """画面用: {"items": [{"genre","from","why","examples"}…], "known": [ジャンル…]}"""
    from .bridges import _con, genre_counts, track_genres
    con = _con(con)
    labels = {i: v["genres"] for i, v in track_genres(con).items() if v["genres"]}
    items = rank(None if track_id is None else int(track_id), con, labels, tag=tag, artist=artist)
    return {"items": items[:limit], "known": [g for g, _ in genre_counts(con)]}


def evaluate(con, use_sound=True, use_artist=True):
    """答え合わせ: ジャンルの付いた曲を1曲ずつ隠して当てる。いちばん多いジャンル（だいたいどの曲にも付く）以外の
    ジャンルが、おすすめの何番目に出るか。戻り値: {"n", "mrr", "top3", "baseline_mrr", "baseline_top3"}
    baseline = よく使う順に並べるだけ"""
    from collections import Counter
    from .bridges import track_genres
    labels = {i: v["genres"] for i, v in track_genres(con).items() if v["genres"]}
    rows = {r["id"]: r for r in con.execute("SELECT id, title, artist FROM tracks")}
    if not use_artist:
        rows = {i: {"id": i, "title": "", "artist": ""} for i in rows}
    top = Counter(g for gs in labels.values() for g in gs).most_common(1)
    major = top[0][0] if top else None
    res = {"n": 0, "mrr": 0.0, "top3": 0, "baseline_mrr": 0.0, "baseline_top3": 0}
    for tid, gs in labels.items():
        minor = gs - {major}
        if not minor:
            continue
        others = Counter(g for i, x in labels.items() if i != tid for g in x)
        base = sorted(others, key=lambda g: (-others[g], g))
        ours = [x["genre"] for x in rank(tid, con, labels, rows=rows, use_sound=use_sound)]
        for order, k in ((ours, ""), (base, "baseline_")):
            r = min((order.index(g) + 1 if g in order else 99) for g in minor)
            res[k + "mrr"] += 1 / r
            res[k + "top3"] += r <= 3
        res["n"] += 1
    for k in ("mrr", "baseline_mrr"):
        res[k] = round(res[k] / max(1, res["n"]), 3)
    return res
