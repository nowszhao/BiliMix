"""输出响度归一：目标 LUFS、真峰值上限、ffmpeg 双遍与无 ffmpeg 回退。"""
import math

import numpy as np
import pytest

from pipeline import tts_loudness

SR = 24000


def _sine(seconds, amplitude, sample_rate=SR, frequency=220.0):
    t = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    return (amplitude * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


def _peak_db(audio):
    return 20.0 * math.log10(max(float(np.max(np.abs(audio))), 1e-9))


def test_k_weighted_loudness_tracks_amplitude():
    quiet = tts_loudness.k_weighted_loudness(_sine(2.0, 0.05), SR)
    loud = tts_loudness.k_weighted_loudness(_sine(2.0, 0.5), SR)
    assert loud - quiet == pytest.approx(20.0, abs=0.6), "10 倍幅度 = +20 LU"


def test_quiet_take_reaches_target_with_peak_ceiling():
    audio, info = tts_loudness.normalize_loudness(_sine(3.0, 0.03), SR, -16.0, -1.5)
    assert info is not None
    assert info["method"] in ("ffmpeg_loudnorm", "k_weighted_gain")
    assert tts_loudness.k_weighted_loudness(audio, SR) == pytest.approx(-16.0, abs=0.8)
    assert _peak_db(audio) <= -1.2
    assert audio.size == int(3.0 * SR), "归一不得改变时长"


def test_loud_take_is_attenuated_to_target():
    audio, info = tts_loudness.normalize_loudness(_sine(3.0, 0.95), SR, -16.0, -1.5)
    assert info["output_lufs"] < info["input_lufs"]
    assert tts_loudness.k_weighted_loudness(audio, SR) == pytest.approx(-16.0, abs=0.8)
    assert _peak_db(audio) <= -1.2


def test_high_crest_take_is_brought_up_without_clipping():
    base = _sine(3.0, 0.02, SR).astype(np.float64)
    base[::4800] = 0.9  # 稀疏尖峰：类似慢速英语里的强爆破音
    base = base.astype(np.float32)
    input_lufs = tts_loudness.k_weighted_loudness(base, SR)
    audio, info = tts_loudness.normalize_loudness(base, SR, -16.0, -1.5)
    assert np.isfinite(audio).all()
    assert _peak_db(audio) <= -1.2, "有尖峰也不能超过峰值上限"
    assert tts_loudness.k_weighted_loudness(audio, SR) > input_lufs + 3.0, "整体仍然被抬响"
    assert audio.size == base.size


def test_disabled_and_too_short_inputs_are_untouched():
    audio = _sine(2.0, 0.1)
    normalized, info = tts_loudness.normalize_loudness(audio, SR, None, -1.5)
    assert info is None and np.array_equal(normalized, audio)

    short = _sine(0.1, 0.1)
    normalized, info = tts_loudness.normalize_loudness(short, SR, -16.0, -1.5)
    assert info is None and np.array_equal(normalized, short)

    silence = np.zeros(SR)
    normalized, info = tts_loudness.normalize_loudness(silence, SR, -16.0, -1.5)
    assert info is None and np.array_equal(normalized, silence)


def test_static_gain_fallback_when_ffmpeg_is_missing(monkeypatch):
    monkeypatch.setattr(tts_loudness, "_ffmpeg_path", lambda: None)
    audio, info = tts_loudness.normalize_loudness(_sine(2.0, 0.05), SR, -16.0, -1.5)
    assert info["method"] == "k_weighted_gain"
    assert info["peak_limited"] is False
    assert tts_loudness.k_weighted_loudness(audio, SR) == pytest.approx(-16.0, abs=0.5)
    assert _peak_db(audio) <= -1.3


def test_fallback_limits_peak_instead_of_clipping(monkeypatch):
    monkeypatch.setattr(tts_loudness, "_ffmpeg_path", lambda: None)
    base = _sine(2.0, 0.05, SR).astype(np.float64)
    base[::9600] = 0.8  # 抬高后会超过峰值上限的尖峰
    audio, info = tts_loudness.normalize_loudness(base.astype(np.float32), SR, -16.0, -1.5)
    assert info["method"] == "k_weighted_gain"
    assert info["peak_limited"] is True
    assert _peak_db(audio) <= -1.4


def test_quiet_high_crest_take_still_reaches_target():
    """低电平 + 高波峰因数（VoxCPM 常见输出）线性增益够不到目标，需动态限幅。"""
    base = _sine(2.5, 0.012, SR).astype(np.float64)
    base[::7200] = 0.55  # 稀疏尖峰把线性增益卡在峰值上限
    audio, info = tts_loudness.normalize_loudness(base.astype(np.float32), SR, -16.0, -1.5)
    assert info["method"] == "ffmpeg_gain_limiter"
    assert info["peak_limited"] is True
    assert tts_loudness.k_weighted_loudness(audio, SR) == pytest.approx(-16.0, abs=1.0)
    assert _peak_db(audio) <= -1.2
