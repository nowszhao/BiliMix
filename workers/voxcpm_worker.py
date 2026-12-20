#!/usr/bin/env python3
"""VoxCPM2 worker — zero-shot Chinese voice cloning.

Same contract as confucius_tts_worker: one task JSON with a jobs list, one WAV
per complete Chinese utterance, plus an atomic .quality.json report.
Only Linux CPU is supported; Apple Silicon MPS produces corrupted audio.
"""
import hashlib
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.files import atomic_json
from pipeline.tts_loudness import normalize_loudness
from pipeline.tts_narration import (
    NarrationQualityError, cached_synthesis_valid, report_path,
    synthesize_narration, write_synthesis,
)

HAN = re.compile(r"[\u3400-\u9fff]")


def _han_count(text):
    return len(HAN.findall(text))


def _normalise(audio, sample_rate, target_lufs, peak_db):
    """Apply target loudness; a level-matching failure must not lose the take."""
    if target_lufs is None:
        return audio, None
    try:
        return normalize_loudness(audio, sample_rate, float(target_lufs), float(peak_db))
    except Exception as exc:  # pragma: no cover - defensive, covered in tts_loudness
        print(f"[VoxCPM2] loudness normalisation skipped: {exc}",
              file=sys.stderr, flush=True)
        return audio, {"error": f"{type(exc).__name__}: {exc}"}


def _write_candidate_takes(output, prepared, report, sample_rate):
    """Persist every valid candidate take next to the committed output.

    The orchestration process re-ranks these takes by speaker similarity; the
    provisional choice stays in ``output_path`` until it says otherwise.
    """
    import soundfile as sf

    records = []
    by_slot = {}
    for take, audio, loudness in prepared:
        path = f"{output}.cand{take['slot']}.wav"
        sf.write(path, audio, sample_rate, subtype="PCM_16")
        with open(path, "rb") as stream:
            digest = hashlib.sha256(stream.read()).hexdigest()
        record = {
            "slot": take["slot"], "seed": take["seed"], "path": path,
            "audio_sha256": digest,
            "duration_seconds": round(len(audio) / sample_rate, 4),
            "score": round(float(take["score"]), 4),
            "warnings": list(take["warnings"]),
            "loudness": loudness,
        }
        records.append(record)
        by_slot[take["slot"]] = (record, audio, loudness)
    selected = report.get("selected_candidate") or {}
    slot = selected.get("slot")
    if slot not in by_slot:
        slot = records[0]["slot"]
    record, audio, loudness = by_slot[slot]
    report["candidates"] = records
    report["selected_candidate"] = {
        **selected, "slot": slot, "seed": record["seed"], "by": "rate",
        "path": record["path"], "audio_sha256": record["audio_sha256"],
    }
    if loudness:
        report["loudness"] = loudness
    return audio


def synthesize_job(model, job, set_seed, sample_rate, cfg):
    """Synthesize one complete utterance.

    Two independent mechanisms share this entry point:

    * short lines (1-3 Han characters) draw three takes and keep the one whose
      duration looks like a natural short reply, because VoxCPM2 occasionally
      leaks training data (e.g. a subscription slogan) into these lines;
    * ``seed_policy='voice'`` renders candidates from the reference-bound seed
      pool (``voice_slots`` takes). Every valid take is written next to the
      output so the caller can pick by speaker similarity; the provisional
      choice here is still the one closest to the target speaking rate.

    Each take is optionally normalised to ``loudness_target`` LUFS before it is
    written, so program level does not depend on the decoder's random draw.
    """
    reference = job["ref_audio"]
    output = job["output_path"]
    text = job["text"]
    lang = job.get("lang", "zh")
    # Dubbing jobs carry no allow-list and stay Chinese-only; the synchronous
    # endpoint opts into extra languages explicitly.
    allowed = job.get("allowed_langs") or ["zh"]
    if lang not in allowed:
        raise ValueError(
            f"VoxCPM2 worker does not allow language {lang!r}; allowed={allowed}")
    if cached_synthesis_valid(output):
        return
    with open(reference, "rb") as stream:
        reference_hash = hashlib.sha256(stream.read()).hexdigest()

    common = dict(
        reference_wav_path=reference,
        cfg_value=cfg.get("cfg_value", 2.0),
        inference_timesteps=cfg.get("inference_timesteps", 10),
        retry_badcase=True,
    )
    # A verbatim transcript of the reference clip enables continuation cloning
    # (prompt_wav_path + prompt_text). The upstream contract requires the pair,
    # so a transcript without the clip, or the reverse, is never sent.
    ref_text = (job.get("ref_text") or "").strip()
    if ref_text:
        common.update(prompt_wav_path=reference, prompt_text=ref_text)
    # Optional inline delivery instruction, e.g. "语速稍快，语气兴奋".
    style = (job.get("style") or "").strip()
    style_prefix = f"({style})" if style else ""
    seed_policy = job.get("seed_policy") or cfg.get("seed_policy") or "text"
    voice_slots = int(job.get("voice_slots") or cfg.get("voice_slots") or 1)
    collect_candidates = seed_policy == "voice" and voice_slots > 1
    loudness_target = cfg.get("loudness_target")
    loudness_peak = cfg.get("loudness_peak", -1.5)

    def generate(chunk, seed, limit):
        set_seed(seed)
        # Style instructions are model conditioning, not spoken text: they are
        # prefixed for the engine only, while duration/rate checks below keep
        # measuring the clean chunk that the caller actually asked for.
        kwargs = dict(common, text=style_prefix + chunk,
                      max_len=max(256, len(chunk) * 4))
        han = _han_count(chunk)
        if 0 < han <= 3:
            target = 0.55 * han + 0.5
            candidates = []
            for k in range(3):
                set_seed(seed + k * 7919)
                wav = np.asarray(model.generate(**kwargs), dtype=np.float32).reshape(-1)
                candidates.append((abs(len(wav) / sample_rate - target), wav))
            return min(candidates, key=lambda item: item[0])[1]
        return np.asarray(model.generate(**kwargs), dtype=np.float32).reshape(-1)

    try:
        result = synthesize_narration(
            text, lang, reference_hash, generate, sample_rate,
            seed_context="voxcpm2",
            rate_profile=(cfg.get("target_cps", 5.8),
                          tuple(cfg.get("soft_cps", (4.2, 7.0)))),
            seed_policy=seed_policy, voice_slots=voice_slots,
            return_candidates=collect_candidates,
        )
    except NarrationQualityError as error:
        atomic_json(report_path(output), {
            **error.report, "engine": "voxcpm2", "error": str(error),
        })
        raise
    if collect_candidates:
        audio, report, candidates = result
    else:
        audio, report = result
        candidates = []
    report = {**report, "seed_policy": seed_policy, "voice_slots": voice_slots}

    if len(candidates) > 1:
        prepared = []
        for take in candidates:
            take_audio, loudness = _normalise(
                take["audio"], sample_rate, loudness_target, loudness_peak)
            prepared.append((take, take_audio, loudness))
        audio = _write_candidate_takes(output, prepared, report, sample_rate)
    else:
        audio, loudness = _normalise(audio, sample_rate, loudness_target, loudness_peak)
        if loudness:
            report["loudness"] = loudness
    write_synthesis(output, audio, sample_rate, {
        **report, "engine": "voxcpm2", "model": cfg.get("model", ""),
    })


def main():
    if len(sys.argv) < 2:
        print("usage: voxcpm_worker.py <task_file.json>", file=sys.stderr)
        sys.exit(1)
    task = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    jobs = task.get("jobs", [])
    if not jobs:
        print(json.dumps({"success": 0, "failed": 0, "results": []}))
        return

    from voxcpm import VoxCPM
    import torch

    cfg = {
        "model": task.get("model", os.environ.get("BILIMIX_VOXCPM_MODEL", "openbmb/VoxCPM2")),
        "cfg_value": task.get("cfg_value", 2.0),
        "inference_timesteps": task.get("inference_timesteps", 10),
        "target_cps": task.get("target_cps", 5.8),
        "soft_cps": task.get("soft_cps", [4.2, 7.0]),
        "seed_policy": task.get("seed_policy", "text"),
        "voice_slots": int(task.get("voice_slots", 1)),
        "loudness_target": task.get("loudness_target"),
        "loudness_peak": task.get("loudness_peak", -1.5),
    }
    t0 = time.time()
    model = VoxCPM.from_pretrained(
        cfg["model"], load_denoiser=False, optimize=False,
        device=task.get("device", "cpu"))
    sample_rate = model.tts_model.sample_rate
    print(f"[VoxCPM2] loaded in {time.time() - t0:.1f}s sr={sample_rate}",
          file=sys.stderr, flush=True)

    def set_seed(seed):
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)

    allowed = task.get("allowed_langs") or ["zh"]
    for job in jobs:
        job["allowed_langs"] = allowed

    results, failed = [], 0
    for i, job in enumerate(jobs, 1):
        try:
            synthesize_job(model, job, set_seed, sample_rate, cfg)
            results.append({"output_path": job["output_path"], "error": None})
        except Exception as exc:
            failed += 1
            print(f"[VoxCPM2] [{i}/{len(jobs)}] failed: {exc}",
                  file=sys.stderr, flush=True)
            results.append({"output_path": job.get("output_path", ""),
                            "error": str(exc)})
    print(json.dumps({"success": len(results) - failed, "failed": failed,
                      "results": results}))


if __name__ == "__main__":
    main()
