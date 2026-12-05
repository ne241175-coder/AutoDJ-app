"""同じ部分に同じラベル（backend/analysis/labels.py）"""
import numpy as np

from backend.analysis import labels as lb


def _song(pattern, rng):
    """pattern: 区間ごとの「部分」の記号（例 "IABCABCDC"）。各部分は8小節。同じ記号は同じ和声・音色（＋少しの揺らぎ）"""
    parts = {}
    ch, mf, secs = [], [], []
    for i, p in enumerate(pattern):
        if p not in parts:
            parts[p] = (rng.random((12, 8)) ** 3, rng.standard_normal((13, 8)))
        c, m = parts[p]
        ch.append(c + 0.05 * rng.random((12, 8)))
        mf.append(m + 0.1 * rng.standard_normal((13, 8)))
        secs.append({"start_bar": 8 * i, "end_bar": 8 * i + 8, "bars": 8, "energy": 0.8 if p == "C" else 0.4,
                     "energy_slope": 0.0, "start": 16.0 * i, "end": 16.0 * i + 16})
    ch = np.hstack(ch)
    return secs, ch / np.linalg.norm(ch, axis=0), np.hstack(mf)


def test_repeated_parts_get_the_same_group():
    rng = np.random.default_rng(0)
    pattern = "IABCABCDCO"
    secs, ch, mf = _song(pattern, rng)
    S = lb.bar_similarity(ch, mf)
    ids = lb.cluster(lb.relative(lb.section_similarity(secs, S)))
    for p in set(pattern):
        same = {ids[i] for i, q in enumerate(pattern) if q == p}
        assert len(same) == 1, (p, ids)
    assert len(set(ids)) == len(set(pattern))


def test_transposed_last_chorus_is_still_the_same_part():
    rng = np.random.default_rng(1)
    secs, ch, mf = _song("ABCABC", rng)
    ch[:, 40:48] = np.roll(ch[:, 40:48], 2, axis=0)       # ラスサビだけ全音上げ
    ids = lb.cluster(lb.relative(lb.section_similarity(secs, lb.bar_similarity(ch, mf))))
    assert ids[2] == ids[5]


def _sections(gids, energies):
    return [{"gid": g, "start_bar": 8 * i, "end_bar": 8 * i + 8, "bars": 8, "energy": e, "energy_slope": 0.0}
            for i, (g, e) in enumerate(zip(gids, energies))]


def test_roles_follow_song_form_and_whole_group_is_chorus():
    # イントロ A B サビ A B サビ Cメロ サビ アウトロ
    gids = [0, 1, 2, 3, 1, 2, 3, 4, 3, 5]
    prob = [0.1, 0.2, 0.3, 0.9, 0.2, 0.3, 0.4, 0.2, 0.8, 0.1]     # 2回目のサビは確率が低いが、同じ部分なのでサビ
    secs = _sections(gids, [0.2, 0.4, 0.5, 0.9, 0.4, 0.5, 0.9, 0.5, 0.9, 0.2])
    lb.assign_roles(secs, prob)
    assert [s["role"] for s in secs] == ["intro", "verse", "prechorus", "chorus", "verse", "prechorus", "chorus",
                                         "bridge", "chorus", "outro"]
    assert secs[3]["label"] == "サビ" and secs[2]["label"] == "Bメロ"


def test_there_is_always_a_chorus():
    secs = _sections([0, 1, 2, 1, 2, 3], [0.2, 0.4, 0.8, 0.4, 0.8, 0.2])
    lb.assign_roles(secs, [0.05] * 6)
    roles = [s["role"] for s in secs]
    assert roles.count("chorus") == 2 and roles[2] == roles[4] == "chorus"


def test_quiet_chorus_is_otchi_sabi():
    names = ["loud_lvl", "perc_lvl"]
    F = np.zeros((48, 2))
    F[32:40] = -1.0                          # 3回目のサビだけ音量もドラムも小さい
    secs = _sections([0, 1, 0, 1, 1, 2], [0.4, 0.9, 0.4, 0.9, 0.5, 0.2])
    lb.assign_roles(secs, [0.1, 0.9, 0.1, 0.9, 0.8, 0.1], F, names)
    assert [s["role"] for s in secs][1:5] == ["chorus", "verse", "chorus", "chorus_drop"]
