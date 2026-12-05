"""サビの判定モデル（backend/analysis/chorus_model.py）と、その学習（learn.learn_chorus の部品）"""
import numpy as np

from backend import learn
from backend.analysis import chorus_model as cm

NAMES = ["a", "vocal_lvl", "rms_lvl"]


def _song(rng):
    """AABCAB C B の形（B=サビ: 同じ和声が3回出て、歌と音量が大きい）"""
    pattern = ["A", "A", "B", "C", "A", "B", "C", "B"]
    keys = {"A": 0, "B": 5, "C": 9}
    chroma, F, sections = [], [], []
    for i, g in enumerate(pattern):
        for k in range(8):
            v = np.full(12, 0.05) + rng.random(12) * 0.02
            v[(keys[g] + k) % 12] = 1.0
            chroma.append(v)
            loud = 1.0 if g == "B" else 0.0
            F.append([rng.random(), loud + rng.random() * 0.1, loud + rng.random() * 0.1])
        sections.append({"start_bar": i * 8, "end_bar": i * 8 + 8, "bars": 8, "start": i * 16.0, "end": i * 16.0 + 16,
                         "energy": 0.9 if g == "B" else 0.4, "low_energy": 0.5, "energy_slope": 0.0,
                         "repetition": 0.8 if g == "B" else 0.5, "group": g, "role": "verse"})
    chroma = np.array(chroma).T
    mfcc = rng.standard_normal((13, chroma.shape[1]))
    return sections, np.array(F), chroma, mfcc, np.array([float(g == "B") for g in pattern])


def test_section_features_shape_and_apply():
    rng = np.random.default_rng(0)
    songs = [_song(rng) for _ in range(6)]
    X = [np.array(cm.section_features(s, F, c, m, NAMES)) for s, F, c, m, _ in songs]
    assert all(x.shape[0] == 8 for x in X)
    assert len({x.shape[1] for x in X}) == 1
    model = cm.fit(np.vstack(X[:5]), np.concatenate([y for *_, y in songs[:5]]))
    model["threshold"] = 0.5
    secs = songs[5][0]
    st = {"sections": secs, "chorus_features": X[5].tolist()}
    assert cm.apply(st, model)
    assert [s["role"] == "chorus" for s in secs] == [bool(v) for v in songs[5][4]]
    assert st["role_source"] == "model"


def test_apply_skips_when_features_do_not_match():
    st = {"sections": [{"role": "verse"}], "chorus_features": [[0.0, 1.0]]}
    assert not cm.apply(st, {"mean": [0, 0, 0], "std": [1, 1, 1], "coef": [0, 0, 0], "intercept": 0, "threshold": 0.5})
    assert not cm.apply({"sections": [], "chorus_features": []}, {"mean": [0]})


def test_chorus_labels_and_score():
    auto = [{"start": 0, "end": 20}, {"start": 20, "end": 40}, {"start": 40, "end": 60}]
    truth = [{"start": 0, "end": 21, "role": "verse"}, {"start": 21, "end": 41, "role": "chorus"},
             {"start": 41, "end": 60, "role": "verse"}]
    lab = learn.chorus_labels(auto, truth)
    assert lab.tolist() == [0.0, 1.0, 0.0]
    r, p, f = learn.chorus_score([(auto, truth, lab)], [[False, True, False]])
    assert (r, p) == (1.0, 1.0)
    r, p, f = learn.chorus_score([(auto, truth, lab)], [[True, True, True]])
    assert r == 1.0 and abs(p - 1 / 3) < 1e-9
