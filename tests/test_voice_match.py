"""候选 take 的说话人相似度择优：改写产物与报告后缓存校验仍然自洽。"""
import json
from pathlib import Path

import numpy as np

from core.files import atomic_json
from pipeline import voice_match
from pipeline.dubbing_plan import file_sha256
from pipeline.tts_narration import cached_synthesis_valid, report_path


def _write_fixture(tmp_path, sims=None, include_candidates=True):
    """构造产物 + 质量报告 + 候选文件。sims 只影响测试里的假嵌入。"""
    folder = tmp_path / "job"
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "main.wav"
    import soundfile as sf

    sf.write(str(output), np.zeros(64, dtype=np.float32), 16000)
    candidates = []
    if include_candidates:
        for slot in range(2):
            path = folder / f"main.wav.cand{slot}.wav"
            sf.write(str(path), np.full(64, slot + 1, dtype=np.float32), 16000)
            candidates.append({
                "slot": slot, "seed": 100 + slot, "path": str(path),
                "audio_sha256": file_sha256(str(path)), "duration_seconds": 0.1,
                "score": 0.0, "warnings": [], "loudness": None,
            })
    report = {
        "schema_version": 1, "policy_version": 2, "language": "zh",
        "reference_sha256": "ref-sha", "chunk_count": 1, "chunks": [{"index": 0}],
        "seed_policy": "voice", "voice_slots": 2,
        "selected_candidate": {"slot": 0, "seed": 100, "warnings": [], "by": "rate"},
        "engine": "voxcpm2", "model": "m",
        "candidates": candidates,
        "audio_sha256": file_sha256(str(output)),
    }
    atomic_json(report_path(str(output)), report)
    return folder, output


def _fake_embedding(table):
    def embed(path):
        key = Path(path).name
        if key not in table:
            raise AssertionError(f"unexpected embedding request: {key}")
        vector = np.asarray(table[key], dtype=np.float64)
        return vector / np.linalg.norm(vector)
    return embed


def test_closest_candidate_replaces_provisional_take_and_keeps_cache_valid(tmp_path, monkeypatch):
    folder, output = _write_fixture(tmp_path)
    original = output.read_bytes()
    monkeypatch.setattr(voice_match, "embedding", _fake_embedding({
        "ref.wav": [1.0, 0.0],
        "main.wav": [0.6, 0.8],              # 暂定候选（槽位 0）与参考相似度 0.6
        "main.wav.cand0.wav": [0.6, 0.8],
        "main.wav.cand1.wav": [0.8, 0.6],    # 槽位 1 与参考相似度 0.8，更贴近
    }))
    summary = voice_match.select_candidate(str(output), str(folder / "ref.wav"),
                                           min_similarity=0.55)
    assert summary["applied"] is True
    assert summary["selected_slot"] == 1 and summary["primary_slot"] == 0
    assert summary["changed"] is True and summary["below_minimum"] is False
    assert summary["similarity"] == 0.8
    assert output.read_bytes() != original
    assert output.read_bytes() == (folder / "main.wav.cand1.wav").read_bytes()

    report = json.loads(report_path(str(output)).read_text(encoding="utf-8"))
    assert report["selected_candidate"]["slot"] == 1
    assert report["selected_candidate"]["by"] == "speaker_similarity"
    assert report["selected_candidate"]["seed"] == 101
    assert report["audio_sha256"] == file_sha256(str(output))
    assert report["voice_selection"]["changed"] is True
    assert [item["slot"] for item in report["voice_selection"]["candidates"]] == [1, 0]
    assert cached_synthesis_valid(str(output)), "改写产物后缓存校验必须仍然通过"


def test_primary_take_keeps_audio_when_it_is_already_closest(tmp_path, monkeypatch):
    folder, output = _write_fixture(tmp_path)
    original = output.read_bytes()
    monkeypatch.setattr(voice_match, "embedding", _fake_embedding({
        "ref.wav": [1.0, 0.0],
        "main.wav": [0.9, 0.1],
        "main.wav.cand0.wav": [0.9, 0.1],
        "main.wav.cand1.wav": [0.5, 0.5],
    }))
    summary = voice_match.select_candidate(str(output), str(folder / "ref.wav"))
    assert summary["applied"] is True and summary["changed"] is False
    assert summary["selected_slot"] == 0
    assert output.read_bytes() == original
    report = json.loads(report_path(str(output)).read_text(encoding="utf-8"))
    assert report["selected_candidate"]["by"] == "speaker_similarity"
    assert report["audio_sha256"] == file_sha256(str(output))
    assert cached_synthesis_valid(str(output))


def test_below_minimum_is_reported_but_best_take_still_wins(tmp_path, monkeypatch):
    folder, output = _write_fixture(tmp_path)
    monkeypatch.setattr(voice_match, "embedding", _fake_embedding({
        "ref.wav": [1.0, 0.0],
        "main.wav": [0.6, 0.8],
        "main.wav.cand0.wav": [0.6, 0.8],
        "main.wav.cand1.wav": [0.3, 0.9],
    }))
    summary = voice_match.select_candidate(str(output), str(folder / "ref.wav"),
                                           min_similarity=0.7)
    assert summary["applied"] is True
    assert summary["below_minimum"] is True
    assert summary["selected_slot"] == 0


def test_missing_candidates_leave_committed_output_untouched(tmp_path, monkeypatch):
    folder, output = _write_fixture(tmp_path, include_candidates=False)
    original = output.read_bytes()
    monkeypatch.setattr(voice_match, "embedding",
                        lambda path: (_ for _ in ()).throw(AssertionError("不应调用嵌入")))
    summary = voice_match.select_candidate(str(output), str(folder / "ref.wav"))
    assert summary == {"applied": False, "reason": "no_candidates"}
    assert output.read_bytes() == original
    assert cached_synthesis_valid(str(output))


def test_embedding_failure_keeps_provisional_take(tmp_path, monkeypatch):
    folder, output = _write_fixture(tmp_path)
    original = output.read_bytes()

    def broken(path):
        raise RuntimeError("speaker model unavailable")

    monkeypatch.setattr(voice_match, "embedding", broken)
    summary = voice_match.select_candidate(str(output), str(folder / "ref.wav"))
    assert summary["applied"] is False
    assert summary["reason"] == "embedding_unavailable"
    assert "speaker model unavailable" in summary["error"]
    assert output.read_bytes() == original
    assert cached_synthesis_valid(str(output))


def test_single_remaining_candidate_is_not_reselected(tmp_path, monkeypatch):
    folder, output = _write_fixture(tmp_path)
    (folder / "main.wav.cand1.wav").unlink()
    monkeypatch.setattr(voice_match, "embedding",
                        lambda path: (_ for _ in ()).throw(AssertionError("不应调用嵌入")))
    summary = voice_match.select_candidate(str(output), str(folder / "ref.wav"))
    assert summary == {"applied": False, "reason": "no_candidates"}


def test_missing_report_is_reported_not_raised(tmp_path):
    folder, output = _write_fixture(tmp_path)
    report_path(str(output)).unlink()
    assert voice_match.select_candidate(str(output), str(folder / "ref.wav")) == {
        "applied": False, "reason": "no_report"}
