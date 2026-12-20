"""音色一致性：参考音色绑定的种子池、候选 take 与回退语义。

全部使用假模型（不加载权重）验证种子与候选协议。
"""
import numpy as np
import pytest

SR = 24000
TEXT = "今天我们要去公园放风筝玩得很开心啊"
SPEED = (5.8, (4.2, 7.0))


def _tone(seconds, sample_rate=SR, amplitude=0.2):
    t = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_voice_seeds_are_bound_to_reference_not_text():
    from pipeline.tts_narration import attempt_seed, voice_seeds

    first = voice_seeds("ref-hash", "voxcpm2", 3)
    assert first == voice_seeds("ref-hash", "voxcpm2", 3), "同参考必须得到同一组种子"
    assert len(set(first)) == 3, "不同槽位必须是不同种子"
    assert voice_seeds("other-ref", "voxcpm2", 3) != first, "不同参考不能共用种子"
    assert attempt_seed("ref-hash", "zh", "句子甲", "voxcpm2", 0) != \
        attempt_seed("ref-hash", "zh", "句子乙", "voxcpm2", 0), \
        "旧策略保持随文本变化，避免与音色池身份混淆"


def test_voice_policy_uses_same_seed_for_different_sentences():
    from pipeline.tts_narration import synthesize_narration

    seen = []

    def generate(chunk, seed, limit):
        seen.append(seed)
        return _tone(2.9)

    synthesize_narration(TEXT, "zh", "ref-hash", generate, SR,
                         seed_context="voxcpm2", rate_profile=SPEED,
                         seed_policy="voice", voice_slots=1)
    first_sentence = list(seen)
    seen.clear()
    synthesize_narration("后来我想明白了你不是不会英语你缺的是现成的句子。",
                         "zh", "ref-hash", generate, SR,
                         seed_context="voxcpm2", rate_profile=SPEED,
                         seed_policy="voice", voice_slots=1)
    assert seen == first_sentence, "同一参考音色的不同句子必须共用同一颗种子"
    assert first_sentence


def test_legacy_text_policy_still_seeds_from_sentence():
    from pipeline.tts_narration import synthesize_narration

    seen = []

    def generate(chunk, seed, limit):
        seen.append(seed)
        return _tone(2.9)

    synthesize_narration(TEXT, "zh", "ref-hash", generate, SR,
                         seed_context="voxcpm2", rate_profile=SPEED)
    first_sentence = list(seen)
    seen.clear()
    synthesize_narration("后来我想明白了你不是不会英语你缺的是现成的句子。",
                         "zh", "ref-hash", generate, SR,
                         seed_context="voxcpm2", rate_profile=SPEED)
    assert seen != first_sentence, "text 策略保持旧行为"


def test_voice_slots_render_candidates_from_the_seed_pool():
    from pipeline.tts_narration import synthesize_narration, voice_seeds

    seen = []

    def generate(chunk, seed, limit):
        seen.append(seed)
        return _tone(2.9)

    audio, report, candidates = synthesize_narration(
        TEXT, "zh", "ref-hash", generate, SR, seed_context="voxcpm2",
        rate_profile=SPEED, seed_policy="voice", voice_slots=3,
        return_candidates=True)
    assert seen == voice_seeds("ref-hash", "voxcpm2", 3)
    assert report["seed_policy"] == "voice" and report["voice_slots"] == 3
    assert len(report["chunks"][0]["candidates"]) == 3
    assert [take["slot"] for take in candidates] == [0, 1, 2]
    assert len({take["seed"] for take in candidates}) == 3
    assert report["selected_candidate"]["slot"] == 0
    assert report["selected_candidate"]["by"] == "rate"
    assert audio.size == candidates[0]["audio"].size > 0


def test_invalid_pool_slot_is_dropped_from_candidates():
    from pipeline.tts_narration import synthesize_narration

    calls = {"count": 0}

    def generate(chunk, seed, limit):
        calls["count"] += 1
        # 槽位 0 输出全静音，必须被节奏检查丢弃
        return np.zeros(SR) if calls["count"] == 1 else _tone(2.9)

    _, report, candidates = synthesize_narration(
        TEXT, "zh", "ref-hash", generate, SR, seed_context="voxcpm2",
        rate_profile=SPEED, seed_policy="voice", voice_slots=3,
        return_candidates=True)
    assert [take["slot"] for take in candidates] == [1, 2]
    measured = report["chunks"][0]["candidates"][0]
    assert measured["slot"] == 0 and measured["reasons"] == ["silent_waveform"]
    assert report["selected_candidate"]["slot"] == 1
    assert report["chunks"][0]["selected_slot"] == 1


def test_single_slot_voice_job_falls_back_to_extra_pool_slots():
    from pipeline.tts_narration import synthesize_narration

    calls = {"count": 0}

    def generate(chunk, seed, limit):
        calls["count"] += 1
        return _tone(2.9) if calls["count"] >= 2 else np.zeros(SR)

    audio, report = synthesize_narration(
        TEXT, "zh", "ref-hash", generate, SR, seed_context="voxcpm2",
        rate_profile=SPEED, seed_policy="voice", voice_slots=1)
    assert calls["count"] == 2
    assert report["selected_candidate"]["slot"] == 1, "首个池槽位不可用时要换下一个池槽位"
    assert audio.size > 0


def test_voice_job_retry_budget_matches_legacy_attempts():
    from pipeline.tts_narration import (
        MAX_ATTEMPTS, NarrationQualityError, synthesize_narration)

    seen = []

    def generate(chunk, seed, limit):
        seen.append(seed)
        return np.zeros(SR)

    with pytest.raises(NarrationQualityError) as error:
        synthesize_narration(TEXT, "zh", "ref-hash", generate, SR,
                             seed_context="voxcpm2", seed_policy="voice",
                             voice_slots=1, max_attempts=MAX_ATTEMPTS)
    assert len(seen) == 1 + MAX_ATTEMPTS, "请求槽位 + 与旧重试预算相同数量的补救槽位"
    report = error.value.report
    assert report["seed_policy"] == "voice"
    assert len(report["candidate_seeds"]) == 1 + MAX_ATTEMPTS


def test_voice_policy_joins_every_chunk_for_each_slot():
    from pipeline.tts_narration import plan_narration, synthesize_narration

    long_text = "这是第一句很长的话，我们要把它读得清楚。" * 5
    chunks = plan_narration(long_text, "zh")
    assert len(chunks) >= 2  # 保证真的走了多分句路径
    calls = {"count": 0}

    def generate(chunk, seed, limit):
        calls["count"] += 1
        spoken = sum(1 for char in chunk if "\u4e00" <= char <= "\u9fff")
        return _tone(spoken / 5.8)  # 每个分句都按 5.8 字/秒朗读

    audio, report, candidates = synthesize_narration(
        long_text, "zh", "ref-hash", generate, SR, seed_context="voxcpm2",
        rate_profile=(5.8, (4.2, 7.0)), seed_policy="voice", voice_slots=2,
        return_candidates=True)
    assert calls["count"] == len(chunks) * 2
    assert len(candidates) == 2
    assert len(report["chunks"]) == len(chunks)
    for take in candidates:
        assert take["audio"].size > int(10.0 * SR)
    assert audio.size == candidates[0]["audio"].size


def test_unknown_seed_policy_and_slot_range_are_rejected():
    from pipeline.tts_narration import VOICE_SLOT_LIMIT, synthesize_narration

    def generate(*args):
        return _tone(1.0)

    with pytest.raises(ValueError):
        synthesize_narration(TEXT, "zh", "ref", generate, SR, seed_policy="voice-typo")
    with pytest.raises(ValueError):
        synthesize_narration(TEXT, "zh", "ref", generate, SR,
                             seed_policy="voice", voice_slots=VOICE_SLOT_LIMIT + 1)
