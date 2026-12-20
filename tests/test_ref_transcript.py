"""参考音频逐字转写：一次 ASR、按参考哈希缓存、异常回退不阻断合成。"""
import json
import os

from core.files import atomic_json
from pipeline import ref_transcript


def _ref(tmp_path, payload=b"reference-audio-bytes"):
    path = tmp_path / "ref.wav"
    path.write_bytes(payload)
    return path


def test_transcript_is_generated_once_and_cached(tmp_path, monkeypatch):
    calls = []

    def fake(path):
        calls.append(path)
        return "我的声音轻松自然表达清晰流畅", "zh"

    monkeypatch.setattr(ref_transcript, "_transcribe", fake)
    ref = _ref(tmp_path)
    result = ref_transcript.reference_transcript(str(ref), "sha-1")
    assert result == ("我的声音轻松自然表达清晰流畅", "transcribed")
    assert len(calls) == 1

    path = ref_transcript.cache_path("sha-1")
    assert os.path.isfile(path)
    record = json.loads(open(path, encoding="utf-8").read())
    assert record["reference_sha256"] == "sha-1"
    assert record["language"] == "zh"
    assert record["text"] == "我的声音轻松自然表达清晰流畅"

    def boom(path):
        raise AssertionError("第二次应命中缓存，不再调用 ASR")

    monkeypatch.setattr(ref_transcript, "_transcribe", boom)
    assert ref_transcript.reference_transcript(str(ref), "sha-1") == (
        "我的声音轻松自然表达清晰流畅", "cached")


def test_cache_is_per_reference_hash(tmp_path, monkeypatch):
    texts = iter(["第一段参考转写", "第二段参考转写"])
    monkeypatch.setattr(ref_transcript, "_transcribe",
                        lambda path: (next(texts), "zh"))
    first = _ref(tmp_path, b"a")
    second = tmp_path / "second.wav"
    second.write_bytes(b"b")
    assert ref_transcript.reference_transcript(str(first), "sha-a") == (
        "第一段参考转写", "transcribed")
    assert ref_transcript.reference_transcript(str(second), "sha-b") == (
        "第二段参考转写", "transcribed")


def test_failure_and_empty_transcript_fall_back(tmp_path, monkeypatch):
    ref = _ref(tmp_path)

    def broken(path):
        raise RuntimeError("asr down")

    monkeypatch.setattr(ref_transcript, "_transcribe", broken)
    assert ref_transcript.reference_transcript(str(ref), "sha-fail") == (
        "", "unavailable")
    assert not os.path.exists(ref_transcript.cache_path("sha-fail"))

    monkeypatch.setattr(ref_transcript, "_transcribe", lambda path: ("   ", "zh"))
    assert ref_transcript.reference_transcript(str(ref), "sha-empty") == (
        "", "unavailable")


def test_corrupt_or_mismatched_cache_is_ignored(tmp_path, monkeypatch):
    calls = []

    def fake(path):
        calls.append(path)
        return "重新转写的结果", "zh"

    monkeypatch.setattr(ref_transcript, "_transcribe", fake)
    ref = _ref(tmp_path)
    path = ref_transcript.cache_path("sha-x")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        stream.write("{bad json")
    assert ref_transcript.reference_transcript(str(ref), "sha-x") == (
        "重新转写的结果", "transcribed")
    assert len(calls) == 1

    atomic_json(path, {"schema_version": 1, "reference_sha256": "other",
                       "text": "别人的转写", "language": "zh"})
    assert ref_transcript.reference_transcript(str(ref), "sha-x") == (
        "重新转写的结果", "transcribed")
    assert len(calls) == 2
