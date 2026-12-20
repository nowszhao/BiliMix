"""VoxCPM2 worker 单元测试：使用假模型，不加载权重、不依赖 GPU/MPS。"""
import json
import math
from pathlib import Path

import numpy as np
import pytest

from workers import voxcpm_worker


def _tone(seconds, sample_rate=16000):
    t = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    return (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


class _FakeModel:
    def __init__(self, seconds=0.8):
        self.seconds = seconds
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs["text"])
        # 短答应短，长句按设定时长；模拟真实引擎的时长分布
        seconds = 0.9 if len(kwargs["text"]) <= 3 else self.seconds
        return _tone(seconds)


def _job(tmp_path, text):
    ref = tmp_path / "ref.wav"
    if not ref.exists():
        ref.write_bytes(b"fake-reference")
    return {"text": text, "ref_audio": str(ref), "lang": "zh",
            "output_path": str(tmp_path / "out.wav")}


def test_normal_utterance_writes_wav_and_engine_report(tmp_path):
    model = _FakeModel(2.9)
    job = _job(tmp_path, "今天我们要去公园放风筝玩得很开心啊")
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert Path(job["output_path"]).is_file()
    report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
    assert report["engine"] == "voxcpm2"
    assert report["model"] == "openbmb/VoxCPM2"
    assert len(model.calls) >= 1


def test_short_line_draws_three_candidates(tmp_path):
    model = _FakeModel(0.9)
    job = _job(tmp_path, "好")
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert len(model.calls) == 3


def test_short_line_keeps_candidate_closest_to_natural_duration(tmp_path):
    class _VariableModel(_FakeModel):
        def generate(self, **kwargs):
            self.calls.append(kwargs["text"])
            # 0.9s 是自然短答；4.0s 更像训练数据泄漏
            return _tone(4.0 if len(self.calls) == 1 else 0.9)

    model = _VariableModel()
    job = _job(tmp_path, "嗯")
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert len(model.calls) == 3
    import soundfile as sf
    assert sf.info(job["output_path"]).duration < 1.5


def test_reference_transcript_enables_continuation_cloning(tmp_path):
    class _RecordingModel:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return _tone(1.2)

    model = _RecordingModel()
    job = _job(tmp_path, "参考转写模式。")
    job["ref_text"] = "这是参考音频的逐字转写。"
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert model.calls, "至少发起一次合成"
    for call in model.calls:
        assert call["reference_wav_path"] == job["ref_audio"]
        assert call["prompt_wav_path"] == job["ref_audio"]
        assert call["prompt_text"] == "这是参考音频的逐字转写。"


def test_missing_transcript_keeps_reference_only_cloning(tmp_path):
    class _RecordingModel:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return _tone(1.2)

    model = _RecordingModel()
    job = _job(tmp_path, "只做参考克隆。")
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert model.calls
    for call in model.calls:
        assert "prompt_wav_path" not in call
        assert "prompt_text" not in call


def test_style_prefixes_engine_text_but_measures_clean_text(tmp_path):
    import hashlib
    import json

    class _RecordingModel:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return _tone(1.5)

    model = _RecordingModel()
    job = _job(tmp_path, "语气测试的一句话。")
    job["style"] = "语速稍快 语气兴奋"
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert model.calls
    for call in model.calls:
        assert call["text"].startswith("(语速稍快 语气兴奋)"), "指令只进入模型条件"
        assert call["text"].endswith("语气测试的一句话。"), "朗读文本本身不得被修改"

    report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
    # 节奏度量必须基于干净文本，否则指令里的汉字会拉高语速判定
    assert report["chunks"][0]["text_sha256"] == hashlib.sha256(
        "语气测试的一句话。".encode()).hexdigest()


def test_without_style_engine_text_is_unchanged(tmp_path):
    class _RecordingModel:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return _tone(1.2)

    model = _RecordingModel()
    job = _job(tmp_path, "原文一字不改。")
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert model.calls
    for call in model.calls:
        assert call["text"] == "原文一字不改。"


def test_non_chinese_is_rejected(tmp_path):
    model = _FakeModel()
    job = _job(tmp_path, "Hello")
    job["lang"] = "en"
    try:
        voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                     {"model": "openbmb/VoxCPM2"})
    except ValueError as exc:
        assert "allowed" in str(exc)
    else:
        raise AssertionError("non-Chinese job should be rejected by default")


def test_english_allowed_only_by_explicit_allow_list(tmp_path):
    model = _FakeModel(2.9)
    job = _job(tmp_path, "Hello there")
    job["lang"] = "en"
    job["allowed_langs"] = ["zh", "en"]
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000,
                                 {"model": "openbmb/VoxCPM2"})
    assert len(model.calls) == 1, "英文短句不应触发中文短句三候选逻辑"


def test_main_end_to_end_with_fake_engine(monkeypatch, tmp_path, capsys):
    """Exercise the real worker entry point without downloading weights."""
    import contextlib
    import io
    import sys
    import types

    class _FakeTTSModel:
        sample_rate = 16000

    class _FakeVoxCPM:
        @classmethod
        def from_pretrained(cls, *args, **kwargs):
            model = _FakeModel(2.9)
            model.tts_model = _FakeTTSModel()
            return model

    fake_voxcpm = types.ModuleType("voxcpm")
    fake_voxcpm.VoxCPM = _FakeVoxCPM
    fake_torch = types.ModuleType("torch")
    fake_torch.manual_seed = lambda seed: None
    monkeypatch.setitem(sys.modules, "voxcpm", fake_voxcpm)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"fake-reference")
    task = {
        "model": "openbmb/VoxCPM2",
        "device": "cpu",
        "jobs": [
            {"text": "今天我们要去公园放风筝玩得很开心啊", "ref_audio": str(ref),
             "lang": "zh", "output_path": str(tmp_path / "a.wav")},
            {"text": "好", "ref_audio": str(ref), "lang": "zh",
             "output_path": str(tmp_path / "b.wav")},
        ],
    }
    task_file = tmp_path / "task.json"
    task_file.write_text(json.dumps(task), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["voxcpm_worker.py", str(task_file)])

    with contextlib.redirect_stderr(io.StringIO()):
        voxcpm_worker.main()
    out = capsys.readouterr().out.strip().splitlines()[-1]
    summary = json.loads(out)
    assert summary["success"] == 2
    assert summary["failed"] == 0
    for job in task["jobs"]:
        assert Path(job["output_path"]).is_file()
        report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
        assert report["engine"] == "voxcpm2"


def test_voice_policy_uses_reference_seed_pool_and_writes_candidates(tmp_path):
    import hashlib

    from pipeline.tts_narration import voice_seeds

    model = _FakeModel(2.9)
    job = _job(tmp_path, "今天我们要去公园放风筝玩得很开心啊")
    seeds = []
    cfg = {"model": "openbmb/VoxCPM2", "seed_policy": "voice", "voice_slots": 3}
    voxcpm_worker.synthesize_job(model, job, seeds.append, 16000, cfg)

    reference_hash = hashlib.sha256(b"fake-reference").hexdigest()
    assert seeds == voice_seeds(reference_hash, "voxcpm2", 3), "候选必须来自参考音色种子池"
    assert len(model.calls) == 3

    report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
    assert report["seed_policy"] == "voice" and report["voice_slots"] == 3
    assert len(report["chunks"][0]["candidates"]) == 3
    assert [record["slot"] for record in report["candidates"]] == [0, 1, 2]
    for record in report["candidates"]:
        candidate = Path(record["path"])
        assert candidate.name.startswith(Path(job["output_path"]).name + ".cand")
        assert candidate.is_file()
        assert record["audio_sha256"]
    assert report["selected_candidate"]["slot"] == 0
    assert report["selected_candidate"]["by"] == "rate"
    assert Path(job["output_path"]).is_file()


def test_voice_slots_one_keeps_single_take_without_candidate_files(tmp_path):
    model = _FakeModel(2.9)
    job = _job(tmp_path, "今天我们要去公园放风筝玩得很开心啊")
    seeds = []
    cfg = {"model": "openbmb/VoxCPM2", "seed_policy": "voice", "voice_slots": 1}
    voxcpm_worker.synthesize_job(model, job, seeds.append, 16000, cfg)
    assert len(model.calls) == 1
    report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
    assert report["seed_policy"] == "voice"
    assert "candidates" not in report, "单候选无需写候选文件，避免额外磁盘占用"
    assert not list(Path(tmp_path).glob("*.cand*.wav"))


def test_loudness_target_is_applied_and_reported(tmp_path):
    import math

    import soundfile as sf

    model = _FakeModel(2.9)
    job = _job(tmp_path, "今天我们要去公园放风筝玩得很开心啊")
    cfg = {"model": "openbmb/VoxCPM2", "seed_policy": "voice", "voice_slots": 1,
           "loudness_target": -16.0, "loudness_peak": -1.5}
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000, cfg)

    report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
    loudness = report["loudness"]
    assert loudness["target_lufs"] == -16.0
    assert loudness["output_lufs"] == pytest.approx(-16.0, abs=0.9)
    assert loudness["output_peak_db"] <= -1.2
    audio, rate = sf.read(job["output_path"], dtype="float32")
    assert rate == 16000
    assert 20 * math.log10(max(float(abs(audio).max()), 1e-9)) <= -1.2


def test_loudness_failure_never_loses_the_take(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("ffmpeg exploded")

    monkeypatch.setattr(voxcpm_worker, "normalize_loudness", boom)
    model = _FakeModel(2.9)
    job = _job(tmp_path, "今天我们要去公园放风筝玩得很开心啊")
    cfg = {"model": "openbmb/VoxCPM2", "seed_policy": "voice", "voice_slots": 1,
           "loudness_target": -16.0, "loudness_peak": -1.5}
    voxcpm_worker.synthesize_job(model, job, lambda seed: None, 16000, cfg)
    report = json.loads(Path(job["output_path"] + ".quality.json").read_text(encoding="utf-8"))
    assert "ffmpeg exploded" in report["loudness"]["error"]
    assert Path(job["output_path"]).is_file()
