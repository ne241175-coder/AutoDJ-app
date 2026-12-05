"""ジャンルをまたぐ「ブリッジ」候補（仕様書 7A 章）。

ジャンルが違っても何かが共通していればつなげる。ここでは
  - テンポの近さ（半分・倍も同じとみなす）
  - キーの相性（Camelot）
  - ノリの近さ（1小節を16分音符16か所に分けた、キックと全体の打撃の型。4つ打ちどうし・8ビートどうしは近い）
を合わせた点数で、別のジャンルの曲を並べる。ジャンルはチームのシート（data/sheet/team_songs.csv の ジャンル1〜3）、
無ければ DB の genre。最終判断は人（試聴して良ければルートに入れる）。
"""
import csv

import numpy as np

from .analysis.key import camelot_distance
from .analysis.rhythm import groove_name
from .db import connect
from .library import load_analysis
from .sheet import SHEET_DIR

W_TEMPO, W_KEY, W_GROOVE = 0.35, 0.25, 0.40


def genres_by_title():
    p = SHEET_DIR / "team_songs.csv"
    out = {}
    if p.exists():
        rows = list(csv.reader(p.read_text(encoding="utf-8-sig").splitlines()))
        for r in rows[1:]:
            if r and r[0].strip():
                out[r[0].strip()] = {g.strip() for g in r[1:4] if g.strip()}
    return out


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


def bridges(track_id, limit=10, con=None, same_genre=False):
    """track_id の曲から、別ジャンルの曲へのブリッジ候補（点数の高い順）"""
    con = con or connect()
    rows = {r["id"]: r for r in con.execute("SELECT id, title, genre FROM tracks WHERE analyzed_at IS NOT NULL")}
    if int(track_id) not in rows:
        raise KeyError(f"曲が見つからないか未解析です: {track_id}")
    gmap = genres_by_title()

    def genres(r):
        return gmap.get(r["title"]) or {g for g in (r["genre"] or "").split(",") if g}
    a_row = rows[int(track_id)]
    a = load_analysis(a_row["id"])
    ga = genres(a_row)
    out = []
    for bid, r in rows.items():
        if bid == a_row["id"]:
            continue
        gb = genres(r)
        if not same_genre and gb and ga and gb <= ga:        # 新しいジャンルが1つも無い曲は除く
            continue
        b = load_analysis(bid)
        if b is None:
            continue
        ts = tempo_score(a["tempo"]["bpm"], b["tempo"]["bpm"])
        ks = key_score(a["key"]["camelot"], b["key"]["camelot"])
        gs = groove_sim(a["tempo"].get("groove"), b["tempo"].get("groove"))
        score = W_TEMPO * ts + W_KEY * ks + W_GROOVE * (gs if gs is not None else 0.5)
        why = []
        if ts >= 0.7:
            why.append(f"テンポが近い（{a['tempo']['bpm']:.0f}→{b['tempo']['bpm']:.0f}）")
        if ks >= 0.8:
            why.append(f"キーの相性◎（{a['key']['camelot']}→{b['key']['camelot']}）")
        na, nb = groove_name(a["tempo"].get("groove")), groove_name(b["tempo"].get("groove"))
        if gs is not None and gs >= 0.85:
            why.append(f"ノリが近い（{nb}どうし）" if na == nb else f"ノリが近い（{round(gs * 100)}%）")
        out.append({"id": bid, "title": r["title"], "genres": sorted(gb), "new_genres": sorted(gb - ga),
                    "score": round(score, 3), "tempo": round(ts, 3), "key": ks,
                    "groove": None if gs is None else round(gs, 3), "groove_name": nb, "why": why})
    out.sort(key=lambda x: -x["score"])
    return {"from": {"id": a_row["id"], "title": a_row["title"], "genres": sorted(ga),
                     "groove_name": groove_name(a["tempo"].get("groove"))}, "items": out[:limit], "total": len(out)}
