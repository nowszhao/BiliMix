"""VoxCPM2 语速策略：默认 Confucius 阈值会把 6 字/秒判成异常并重试。"""
import numpy as np

from pipeline.tts_narration import synthesize_narration

TEXT = "今天我们要去公园放风筝玩得很开心啊"
SR = 16000


def _tone(seconds):
    t = np.arange(int(seconds * SR), dtype=np.float32) / SR
    return (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def _generate(_chunk, _seed, _limit):
    # 17 汉字 / 2.9 秒 ≈ 5.9 字每秒，符合 VoxCPM2 实测语速
    return _tone(2.9)


def test_default_profile_retries_fast_voxcpm_output():
    audio, report = synthesize_narration(TEXT, "zh", "ref-hash", _generate, SR)
    attempts = report["chunks"][0]["attempts"]
    assert len(attempts) > 1
    assert audio.size > 0


def test_voxcpm_rate_profile_accepts_native_speed():
    audio, report = synthesize_narration(
        TEXT, "zh", "ref-hash", _generate, SR,
        rate_profile=(5.8, (4.2, 7.0)))
    attempts = report["chunks"][0]["attempts"]
    assert len(attempts) == 1
    assert attempts[0]["chars_per_second"] > 5.2
    assert report["chunks"][0]["warnings"] == []
    assert audio.size > 0


def test_voice_policy_reuses_same_seed_across_different_sentences():
    seeds = []

    def generate(_chunk, seed, _limit):
        seeds.append(seed)
        return _tone(2.9)

    rate = (5.8, (4.2, 7.0))
    synthesize_narration(TEXT, "zh", "ref-hash", generate, SR,
                         rate_profile=rate, seed_policy="voice")
    synthesize_narration("明天我们一起去海边捡贝壳玩得特别开心啊", "zh",
                         "ref-hash", generate, SR,
                         rate_profile=rate, seed_policy="voice")
    assert len(seeds) == 2
    assert seeds[0] == seeds[1], "同一参考音色的种子不能随句子文本变化"


def test_voice_policy_accepts_soft_rate_warning_without_resampling():
    calls = []

    def generate(_chunk, seed, _limit):
        calls.append(seed)
        return _tone(4.6)  # 17 汉字约 3.7 字/秒，仅超出软区间，不是硬失败

    audio, report = synthesize_narration(
        TEXT, "zh", "ref-hash", generate, SR,
        rate_profile=(5.8, (4.2, 7.0)), seed_policy="voice")
    assert len(calls) == 1
    assert report["chunks"][0]["warnings"] == ["rate_outside_preferred_range"]
    assert audio.size > 0
