"""Choose the synthesized take whose speaker matches the reference voice.

Timing checks in :mod:`pipeline.tts_narration` already drop broken takes, but a
take can be fluent and still drift towards another speaker (especially with
style instructions or a retry). When the worker runs VoxCPM2 with a
voice-stable seed pool it writes every valid candidate next to the committed
output; this module embeds the reference and each candidate with the project's
speaker-embedding model and re-commits the closest take.

The embedding model is the pyannote community-1 embedding used for speaker
verification. It is loaded lazily in the orchestration process and failure is
never fatal: the provisional (rate-based) take stays committed.
"""
import json
import math
import os
import shutil
import tempfile
import threading
from pathlib import Path

import numpy as np

from core.files import atomic_json
from pipeline.dubbing_plan import file_sha256
from pipeline.tts_narration import report_path

DEFAULT_MIN_SIMILARITY = 0.55

_EMBEDDER = None
_EMBEDDER_ERROR = None
_EMBEDDER_LOCK = threading.Lock()
_INFERENCE_LOCK = threading.Lock()


def _load_embedder():
    """Load the pyannote embedding model once per process."""
    global _EMBEDDER, _EMBEDDER_ERROR
    if _EMBEDDER is not None:
        return _EMBEDDER
    with _EMBEDDER_LOCK:
        if _EMBEDDER is not None:
            return _EMBEDDER
        if _EMBEDDER_ERROR is not None:
            raise RuntimeError(_EMBEDDER_ERROR)
        try:
            from pipeline.model_runtime import configure_diarization_environment
            model = configure_diarization_environment()
            from pyannote.audio import Pipeline
            pipeline = Pipeline.from_pretrained(
                model, token=os.environ.get("HF_TOKEN") or None)
            _EMBEDDER = pipeline._embedding
        except Exception as error:  # remember so unavailable models fail fast
            _EMBEDDER_ERROR = f"{type(error).__name__}: {error}"
            raise RuntimeError(_EMBEDDER_ERROR) from error
        return _EMBEDDER


def reset_embedder():
    """Clear the cached model (tests and explicit memory release)."""
    global _EMBEDDER, _EMBEDDER_ERROR
    with _EMBEDDER_LOCK:
        _EMBEDDER = None
        _EMBEDDER_ERROR = None


def embedding(path):
    """Unit-norm speaker embedding of a WAV file, or None when too short."""
    import soundfile as sf
    import torch
    from scipy.signal import resample_poly

    model = _load_embedder()
    samples, sample_rate = sf.read(path, dtype="float32", always_2d=True)
    samples = samples.mean(axis=1)
    target_rate = int(model.sample_rate)
    if int(sample_rate) != target_rate:
        divisor = math.gcd(int(sample_rate), target_rate)
        samples = resample_poly(samples, target_rate // divisor,
                                int(sample_rate) // divisor).astype("float32")
    if samples.size < getattr(model, "min_num_samples", 400):
        return None
    with _INFERENCE_LOCK, torch.inference_mode():
        vector = np.asarray(model(torch.from_numpy(
            np.asarray(samples, dtype=np.float32))[None, None, :]))[0]
    norm = float(np.linalg.norm(vector))
    return vector / norm if np.isfinite(norm) and norm > 0 else None


def similarity(path_a, path_b):
    """Cosine similarity of two recordings' speaker embeddings."""
    first, second = embedding(path_a), embedding(path_b)
    if first is None or second is None:
        return None
    return float(first @ second)


def select_candidate(output_path, reference_audio, min_similarity=None):
    """Re-commit the candidate take closest to the reference voice.

    Returns a JSON-serialisable summary. Problems with the model or missing
    candidates are reported in the summary instead of raised, because a
    provisional take is already committed and usable.
    """
    minimum = DEFAULT_MIN_SIMILARITY if min_similarity is None else float(min_similarity)
    report_file = report_path(output_path)
    try:
        report = json.loads(Path(report_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"applied": False, "reason": "no_report"}
    candidates = [item for item in (report.get("candidates") or [])
                  if isinstance(item, dict) and item.get("path")
                  and os.path.isfile(item["path"])]
    if len(candidates) < 2:
        return {"applied": False, "reason": "no_candidates"}
    selected = dict(report.get("selected_candidate") or {})
    primary_slot = selected.get("slot")
    summary = {"applied": False, "reason": "", "primary_slot": primary_slot,
               "selected_slot": primary_slot, "changed": False,
               "min_similarity": minimum}
    try:
        reference_vector = embedding(reference_audio)
        if reference_vector is None:
            summary["reason"] = "embedding_unavailable"
            return summary
        scored = []
        for candidate in candidates:
            vector = embedding(candidate["path"])
            if vector is None:
                continue
            scored.append((float(reference_vector @ vector), candidate))
    except Exception as error:
        summary["reason"] = "embedding_unavailable"
        summary["error"] = f"{type(error).__name__}: {error}"
        print(f"[voice-match] 说话人模型不可用，保留语速候选: {error}", flush=True)
        return summary
    if not scored:
        summary["reason"] = "embedding_unavailable"
        return summary

    scored.sort(key=lambda pair: (pair[0], -int(pair[1].get("slot", 0))), reverse=True)
    best_score, best = scored[0]
    changed = best.get("slot") != primary_slot
    summary.update({
        "applied": True, "reference_sha256": report.get("reference_sha256", ""),
        "selected_slot": best.get("slot"), "similarity": round(best_score, 4),
        "changed": changed, "below_minimum": best_score < minimum,
        "candidates": [{"slot": item.get("slot"), "seed": item.get("seed"),
                        "similarity": round(score, 4)} for score, item in scored],
    })
    if changed:
        target = Path(output_path)
        handle, temporary = tempfile.mkstemp(prefix=".voice-", suffix=".wav",
                                             dir=str(target.parent))
        os.close(handle)
        try:
            shutil.copyfile(best["path"], temporary)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    digest = file_sha256(output_path)
    updated = {
        **report,
        "audio_sha256": digest,
        "selected_candidate": {
            **selected, "slot": best.get("slot"), "seed": best.get("seed"),
            "by": "speaker_similarity", "similarity": round(best_score, 4),
            "audio_sha256": digest,
        },
        "voice_selection": summary,
    }
    atomic_json(report_file, updated)
    return summary
