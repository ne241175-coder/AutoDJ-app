"""1曲を解析して JSON 化できる dict を返す。"""
import time
from pathlib import Path
import numpy as np
import librosa

from ..config import SR, ONSET_HOP, FEAT_HOP, ANALYZER_VERSION, SCHEMA_VERSION
from . import rhythm, key as keymod, structure, tempo_model
from .feel import offbeat_features


def _music_bounds(y, sr):
    _, idx = librosa.effects.trim(y, top_db=45)
    return idx[0] / sr, idx[1] / sr


def override_grid(tempo_override, duration):
    """人が直した拍（画面の「拍を直す」）: BPM と、ある小節頭の時刻から等間隔の拍と小節頭を作る"""
    bpm = float(tempo_override["bpm"])
    P = 60.0 / bpm
    d0 = float(tempo_override["downbeat"])
    meter = int(tempo_override.get("meter", 4))
    k = np.arange(-int(np.floor(d0 / P)), int(np.floor((duration - d0) / P)) + 1)
    beats = d0 + P * k
    keep = (beats >= 0) & (beats < duration)
    beats, k = beats[keep], k[keep]
    downbeats = beats[(k % meter) == 0]
    return beats, bpm, {"meter": meter, "phase": int(np.flatnonzero((k % meter) == 0)[0]) if len(downbeats) else 0,
                        "downbeats": downbeats, "confidence": 1.0}


def analyze_file(path, sr=SR, verbose=False, tempo_override=None, use_stems=True):
    """tempo_override: {"bpm", "downbeat"（小節頭の時刻）, "meter"} を渡すと、拍・小節頭はそれを使う（人が直した拍）"""
    t_start = time.time()
    log = (lambda *a: print("  ", *a)) if verbose else (lambda *a: None)

    y, sr = librosa.load(str(path), sr=sr, mono=True)
    duration = len(y) / sr
    music_start, music_end = _music_bounds(y, sr)
    y_harm, y_perc = librosa.effects.hpss(y, margin=(1.0, 2.0))
    log(f"読み込み {duration:.1f}s / HPSS 完了")

    # --- リズム ---
    oenv, oenv_low = rhythm.onset_envelopes(y_perc, sr, ONSET_HOP)
    bpm_est, bpm_cands = rhythm.estimate_bpm(oenv, sr, ONSET_HOP)
    bpm_est, _ = rhythm.resolve_octave(bpm_est, oenv_low, sr, ONSET_HOP)
    if tempo_override:
        beats, bpm, db_override = override_grid(tempo_override, duration)
        stable, consistency, uncertain = True, 1.0, []
    else:
        beats, bpm, stable, consistency, uncertain = rhythm.track_beats(oenv, sr, ONSET_HOP, duration, bpm_est,
                                                                        oenv_low=oenv_low)
        db_override = None
        # 人が直した拍から学んだ「倍・半分」（analysis/tempo_model.py。直した曲がたまるまでは何もしない）
        from .feel import offbeat_features as _feel
        tmodel = tempo_model.load_model()
        if tmodel and (tmodel.get("octave") or {}).get("enabled"):
            f = tempo_model.predict_octave(tmodel, {"bpm": bpm, "candidates": bpm_cands, "feel": _feel(y, sr, beats)})
            if f == 2.0:
                beats = np.sort(np.concatenate([beats, (beats[:-1] + beats[1:]) / 2]))
                bpm *= 2
            elif f == 0.5:
                o = rhythm._peaky(oenv)
                fr = librosa.time_to_frames(beats, sr=sr, hop_length=ONSET_HOP).clip(0, len(o) - 1)
                k = int(np.argmax([o[fr[0::2]].mean(), o[fr[1::2]].mean()]))
                beats, bpm = beats[k::2], bpm / 2
    log(f"BPM {bpm:.2f}（{'固定グリッド' if stable else '可変'}）")

    # --- 和声 ---
    chroma, tuning, bass_ch, treble_ch = keymod.harmonic_chroma(y_harm, sr, FEAT_HOP, split=True)
    key = keymod.estimate_key(chroma, sr, FEAT_HOP)
    log(f"Key {key['name']} ({key['camelot']}) conf={key['confidence']}")

    db = db_override or rhythm.find_downbeats(beats, oenv, oenv_low, ONSET_HOP, chroma, FEAT_HOP, sr,
                                              weights=tempo_model.downbeat_weights(tempo_model.load_model()))
    downbeats = np.asarray(db["downbeats"])
    beat_period = 60.0 / bpm
    # 小節番号は「音が鳴り始めた位置以降の最初の小節頭」を 0 とする
    first = int(np.searchsorted(downbeats, music_start - 0.25 * beat_period))
    bars_t = downbeats[first:]
    bars_t = bars_t[bars_t < music_end]

    # --- 構造用の特徴 ---
    mel = librosa.feature.melspectrogram(y=y, sr=sr, n_fft=2048, hop_length=FEAT_HOP, n_mels=64, fmin=30)
    mel_db = librosa.power_to_db(mel, ref=np.max)
    mfcc = librosa.feature.mfcc(S=mel_db, n_mfcc=13)
    freqs = librosa.mel_frequencies(n_mels=66, fmin=30, fmax=sr / 2)[1:-1]
    low_db = librosa.power_to_db(mel[freqs < 150].sum(0) + 1e-10, ref=mel.sum(0).max())
    rms_db = librosa.amplitude_to_db(librosa.feature.rms(y=y, hop_length=FEAT_HOP)[0], ref=1.0)
    rp = librosa.feature.rms(y=y_perc, hop_length=FEAT_HOP)[0]
    rh = librosa.feature.rms(y=y_harm, hop_length=FEAT_HOP)[0]
    nf = min(mfcc.shape[1], chroma.shape[1], len(rms_db), len(rp), len(low_db), bass_ch.shape[1])
    frame_times = librosa.frames_to_time(np.arange(nf), sr=sr, hop_length=FEAT_HOP)
    feats = {
        "chroma": chroma[:, :nf], "mfcc": mfcc[:, :nf], "rms_db": rms_db[:nf],
        "low_db": low_db[:nf], "perc_ratio": (rp / (rp + rh + 1e-9))[:nf],
        "bass_chroma": bass_ch[:, :nf], "treble_chroma": treble_ch[:, :nf],
    }
    from .extra_features import extra_bar_features
    from .stems import stem_features
    stem = None
    if use_stems:
        try:
            stem = stem_features(path, Path(path).stem)       # 音源分離（入っていれば・キャッシュがあれば）
        except Exception as e:                                  # 分離に失敗しても解析は続ける
            log(f"音源分離をとばしました: {e}")
    if stem is not None:
        nf2 = min(nf, stem["vocal_chroma"].shape[1])
        feats["vocal_chroma"] = np.pad(stem["vocal_chroma"][:, :nf2], ((0, 0), (0, nf - nf2)))
        feats["stem_bass_chroma"] = np.pad(stem["bass_chroma"][:, :nf2], ((0, 0), (0, nf - nf2)))
    extra = extra_bar_features(y, sr, bars_t, duration, stem=stem)
    st = structure.analyze_structure(bars_t, duration, frame_times, feats, extra=extra)
    log(f"セクション {len(st['sections'])} 個")

    return {
        "schema_version": SCHEMA_VERSION,
        "analyzer_version": ANALYZER_VERSION,
        "duration": round(duration, 3),
        "music_start": round(music_start, 3),
        "music_end": round(music_end, 3),
        "tempo": {
            "bpm": round(float(bpm), 2),
            "stable": bool(stable),
            # 人が画面で直した拍を使ったか（data/checks/<id>.tempo.json）
            "source": "manual" if tempo_override else "auto",
            "grid_consistency": round(consistency, 3),
            # 可変テンポ曲で、拍の手がかりが弱く補間で埋めた区間（ビートマッチ非推奨）
            "uncertain_beat_ranges": uncertain,
            "candidates": bpm_cands,
            "half_double": [round(bpm / 2, 2), round(bpm * 2, 2)],
            # 体感テンポ用（拍の裏で低音がどれだけ鳴っているか。backend/analysis/feel.py）
            "feel": offbeat_features(y, sr, beats),
            # ノリの型（16分音符ごとの打撃の強さ。ジャンル横断のブリッジ候補に使う）
            "groove": rhythm.groove_pattern(bars_t, oenv, oenv_low, sr, ONSET_HOP, duration),
        },
        "beats": [round(float(t), 4) for t in beats],
        "meter": db["meter"],
        "downbeat_confidence": db["confidence"],
        "downbeat_phase_feats": db.get("phase_feats"),      # 小節頭の決め方を学ぶ材料（tempo_model）
        "bars": [round(float(t), 4) for t in bars_t],
        "key": {**key, "tuning_cents": round(float(tuning) * 100, 1)},
        "structure": st,
        "loudness_db": round(float(np.mean(rms_db[rms_db > rms_db.max() - 40])), 2),
        "elapsed_sec": round(time.time() - t_start, 1),
    }
