"""v0.5 の追加: 拍の直しからの学習・ブリッジ候補・学習の記録・役割の確かさ・確かめる曲の順"""
import json

import numpy as np
import pytest

from backend.analysis import tempo_model as tm


def _tempo(bpm, dbl, low_off):
    return {"bpm": bpm, "candidates": [[bpm, 1.0], [bpm * 2, dbl]], "feel": {"low_off": low_off, "double": dbl}}


def test_octave_model_learns_from_corrections(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "MODEL_PATH", tmp_path / "tempo.json")
    rng = np.random.default_rng(0)
    tempos = []
    for i in range(12):            # 速いロックを半分で拾った曲（倍テンポが強く、裏の低音も強い）→ 人が倍に直した
        fast = i % 2 == 0
        b = 90 + rng.random() * 8
        t = _tempo(b, 0.9 if fast else 0.2, 1.1 if fast else 0.2)
        tempos.append({"auto_tempo": t, "auto_bpm": b, "bpm": b * 2 if fast else b})
    m = tm.learn(tempos, log=lambda *a: None)
    assert m["octave"]["enabled"] and m["octave"]["cv_hits"] > m["octave"]["baseline_hits"]
    assert tm.predict_octave(m, _tempo(94, 0.95, 1.2)) == 2.0
    assert tm.predict_octave(m, _tempo(94, 0.1, 0.1)) == 1.0
    assert json.loads((tmp_path / "tempo.json").read_text())["n_checked"] == 12


def test_downbeat_weights_learned_only_when_better(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "MODEL_PATH", tmp_path / "tempo.json")
    # 低域は 0 番目、和声の変化は 2 番目が強い。人が直した小節頭は いつも 2 番目 → 和声の変化を重く
    pf = {"low": [1.0, 0, 0, 0], "nov": [0, 0, 0.8, 0], "full": [0.2, 0, 0, 0]}
    tempos = [{"auto_phase_feats": pf, "true_phase": 2} for _ in range(6)]
    m = tm.learn(tempos, log=lambda *a: None)
    assert m["downbeat"]["enabled"] and m["downbeat"]["hits"] == 6 and m["downbeat"]["baseline_hits"] == 0
    w = tm.downbeat_weights(m)
    assert w["nov"] * 0.8 > w["low"] * 1.0 + w["full"] * 0.2
    assert tm.learn(tempos[:2], log=lambda *a: None) is None      # 少なすぎるうちは学ばない


def test_groove_similarity_and_name():
    from backend.analysis.rhythm import groove_name
    from backend.bridges import groove_sim, tempo_score
    four = {"low": [1, 0, 0, 0] * 4, "full": [1, 0, .5, 0] * 4}
    eight = {"low": [1, 0, 0, 0, 0, 0, 0, 0, .9, 0, .4, 0, 0, 0, 0, 0], "full": [1, 0, .5, 0] * 4}
    assert groove_name(four) == "4つ打ち" and groove_name(eight) == "8ビート"
    assert groove_sim(four, four) > 0.99 and groove_sim(four, eight) < groove_sim(four, four)
    assert tempo_score(128, 64) == pytest.approx(1.0) and tempo_score(128, 150) == 0.0


def test_role_conf_scales_section_preference():
    from backend.mixplan import Song, link_features
    secs = [{"role": "verse", "start": 0.0, "end": 16.0, "role_conf": 0.5},
            {"role": "chorus", "start": 16.0, "end": 32.0, "role_conf": 0.4}]
    bars = [i * 2.0 for i in range(16)]
    a = Song(1, "a", "x", 40.0, 120.0, "8B", bars, secs, "auto", 0.0, energy=[0.5] * 16)
    b = Song(2, "b", "y", 40.0, 120.0, "8B", bars, [dict(s, role_conf=None) for s in secs], "sheet", 0.0, energy=[0.5] * 16)
    f = link_features(a, b, 32.0, 16.0, "chorus", "chorus")
    assert f["out_chorus"] == pytest.approx(0.4) and f["in_chorus"] == 1.0


def test_learn_value_prefers_unsure_songs():
    from backend.app import _learn_value
    sure = {"structure": {"sections": [{"boundary_confidence": 1, "chorus_prob": 0.95, "role_prob": 0.95}] * 4}}
    unsure = {"structure": {"sections": [{"boundary_confidence": 0.5, "chorus_prob": 0.5, "role_prob": 0.3}] * 4}}
    assert _learn_value(unsure) > _learn_value(sure)


def test_history_is_appended(tmp_path, monkeypatch):
    from backend import learn as L
    monkeypatch.setattr(L, "HISTORY_PATH", tmp_path / "h.jsonl")
    L.record_history({"cv_model_f": 0.7, "n_songs": 3}, {"cv": {"chorus_all": 0.6}, "n_songs": 3}, reason="テスト")
    L.record_history({"cv_model_f": 0.72}, {"cv": {"chorus_all": 0.65}, "n_songs": 4})
    h = L.load_history()
    assert [x["boundary_f"] for x in h] == [0.7, 0.72] and h[0]["reason"] == "テスト" and h[1]["n_songs"] == 4
