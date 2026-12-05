"""音源分離（Demucs）で、歌・ベース・ドラムを分けた特徴量（任意）。

`pip install -r requirements-stems.txt`（torch・demucs）を入れたときだけ使う。入っていなければ何もしない。
分離は重い（Apple の GPU で 4分の曲に約1分）ので、分離した音そのものは残さず、フレームごとの特徴量だけを
data/cache/stems/<曲のID>.npz に残して使い回す（1曲 0.5MB ほど。音源が変わったら作り直す）。

取り出すもの（解析と同じ 22050Hz・hop 512 のフレーム）
  vocal_chroma  歌のクロマ（メロディ）。A メロとサビはコードが近くてもメロディが違う
  vocal_db      歌の音量（dB）。歌のない間奏・イントロ、歌が続くサビを見分ける
  vocal_pitch   歌の音の高さ（MIDI 番号、歌が小さい所は NaN）。サビは音域が上がりやすい
  bass_chroma   ベースのクロマ（根音の動き＝コード進行）
  drum_onset    ドラムだけの立ち上がり（ほかの楽器に邪魔されない）
"""
import os
from pathlib import Path

import numpy as np

from ..config import DATA_DIR, FEAT_HOP, SR

CACHE_DIR = DATA_DIR / "cache" / "stems"
VERSION = 1
_model = None


def available():
    if os.environ.get("AUTODJ_STEMS", "1") == "0":
        return False
    try:
        import demucs  # noqa: F401
        import torch  # noqa: F401
        return True
    except Exception:
        return False


def _cache_path(key):
    return CACHE_DIR / f"{key}.npz"


def load_cached(key, stamp):
    p = _cache_path(key)
    if not p.exists():
        return None
    try:
        z = np.load(p, allow_pickle=False)
        if int(z["version"]) != VERSION or str(z["stamp"]) != str(stamp):
            return None
        return {k: z[k].astype(np.float32) for k in z.files if k not in ("version", "stamp")}
    except Exception:
        return None


def _get_model():
    global _model
    if _model is None:
        from demucs.pretrained import get_model
        _model = get_model("htdemucs")
        _model.eval()
    return _model


def separate(path):
    """{"vocals", "bass", "drums"}: 22050Hz モノラル"""
    import librosa
    import torch
    from demucs.apply import apply_model
    m = _get_model()
    y, _ = librosa.load(str(path), sr=m.samplerate, mono=False)
    if y.ndim == 1:
        y = np.stack([y, y])
    dev = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    with torch.no_grad():
        out = apply_model(m, torch.tensor(y)[None].float(), device=dev, split=True, overlap=0.1, progress=False)[0]
    res = {}
    for name in ("vocals", "bass", "drums"):
        x = out[m.sources.index(name)].mean(0).cpu().numpy()
        res[name] = librosa.resample(x, orig_sr=m.samplerate, target_sr=SR)
    return res


def features_from_stems(st):
    import librosa
    from . import key as keymod
    v = st["vocals"]
    fmin = librosa.note_to_hz("C3")
    C = np.abs(librosa.cqt(v, sr=SR, hop_length=FEAT_HOP, fmin=fmin, n_bins=12 * 4 * 3, bins_per_octave=36))
    L = np.log1p(10.0 * C / (C.max() + 1e-12))
    vchroma = librosa.filters.cq_to_chroma(n_input=L.shape[0], bins_per_octave=36, n_chroma=12, fmin=fmin) @ L
    vdb = librosa.amplitude_to_db(librosa.feature.rms(y=v, hop_length=FEAT_HOP)[0], ref=1.0)
    # 音の高さ: CQT の強さで重み付けした平均の音程（MIDI）。歌が小さいフレームは NaN
    midi = librosa.hz_to_midi(librosa.cqt_frequencies(n_bins=C.shape[0], fmin=fmin, bins_per_octave=36))
    w = C ** 2
    pitch = (w * midi[:, None]).sum(0) / (w.sum(0) + 1e-12)
    pitch[vdb < np.percentile(vdb, 95) - 25] = np.nan
    bchroma, _ = keymod.harmonic_chroma(st["bass"], SR, FEAT_HOP)
    donset = librosa.onset.onset_strength(y=st["drums"], sr=SR, hop_length=FEAT_HOP)
    n = min(vchroma.shape[1], len(vdb), bchroma.shape[1], len(donset))
    return {"vocal_chroma": vchroma[:, :n], "vocal_db": vdb[:n], "vocal_pitch": pitch[:n],
            "bass_chroma": bchroma[:, :n], "drum_onset": donset[:n]}


def stem_features(path, key, force=False):
    """分離した特徴量（キャッシュがあればそれ）。使えないときは None"""
    p = Path(path)
    stamp = f"{p.stat().st_size}-{int(p.stat().st_mtime)}" if p.exists() else ""
    if not force:
        c = load_cached(key, stamp)
        if c is not None:
            return c
    if not available():
        return None
    f = features_from_stems(separate(p))
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(_cache_path(key), version=VERSION, stamp=stamp,
                        **{k: np.asarray(v, np.float16) for k, v in f.items()})
    return f
