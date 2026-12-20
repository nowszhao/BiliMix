"""Target-loudness normalisation for synthesized speech.

VoxCPM2 waveforms come out at whatever level the decoder produced, so consecutive
sentences can differ by more than 10 LU and jump in volume at every splice.
``normalize_loudness`` brings one utterance to a common programme loudness
(EBU R128 integrated LUFS) with a true-peak ceiling.

ffmpeg's two-pass ``loudnorm`` is preferred because it reaches the target on
high-crest material (slow speech with sharp plosives) without clipping. When
ffmpeg is unavailable the fallback measures BS.1770 K-weighted loudness in numpy
and applies a static gain, scaling back if the sample peak would exceed the
ceiling. Both paths are deterministic.
"""
import json
import math
import os
import re
import shutil
import subprocess
import tempfile

import numpy as np

DEFAULT_TARGET_LUFS = -16.0
DEFAULT_PEAK_DB = -1.5
MIN_DURATION_SECONDS = 0.25  # shorter clips cannot be gated reliably


def _db(value):
    return 20.0 * math.log10(max(float(value), 1e-12))


def k_weighted_loudness(audio, sample_rate):
    """Integrated loudness (LUFS) of a mono waveform per ITU-R BS.1770-4."""
    from scipy.signal import lfilter, resample_poly

    samples = np.asarray(audio, dtype=np.float64).reshape(-1)
    if samples.size == 0:
        return -70.0
    if int(sample_rate) != 48000:
        divisor = math.gcd(int(sample_rate), 48000)
        samples = resample_poly(samples, 48000 // divisor, int(sample_rate) // divisor)
    # K-weighting: high-shelf pre-filter followed by the RLB high-pass (48 kHz).
    shelf_b = [1.53512485958697, -2.69169618940638, 1.19839281085285]
    shelf_a = [1.0, -1.69065929318241, 0.73248077421585]
    highpass_b = [1.0, -2.0, 1.0]
    highpass_a = [1.0, -1.99004745483398, 0.99007225036621]
    weighted = lfilter(highpass_b, highpass_a, lfilter(shelf_b, shelf_a, samples))
    block = int(0.4 * 48000)
    hop = int(0.1 * 48000)
    if len(weighted) < block:
        weighted = np.pad(weighted, (0, block - len(weighted)))
    energy = np.array([np.mean(weighted[start:start + block] ** 2)
                       for start in range(0, len(weighted) - block + 1, hop)])
    with np.errstate(divide="ignore"):
        block_loudness = -0.691 + 10.0 * np.log10(np.maximum(energy, 1e-12))
    absolute_gate = energy[block_loudness > -70.0]
    if absolute_gate.size == 0:
        return -70.0
    absolute_loudness = -0.691 + 10.0 * math.log10(float(np.mean(absolute_gate)))
    relative_gate = energy[(block_loudness > -70.0) &
                           (block_loudness > absolute_loudness - 10.0)]
    if relative_gate.size == 0:
        return float(absolute_loudness)
    return float(-0.691 + 10.0 * math.log10(float(np.mean(relative_gate))))


def _measure(audio, sample_rate):
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    peak = _db(float(np.max(np.abs(samples)))) if samples.size else -120.0
    return k_weighted_loudness(samples, sample_rate), peak


def _ffmpeg_path():
    return shutil.which("ffmpeg")


def _parse_loudnorm_json(stderr):
    match = re.search(r"\{\s*\"input_i\".*?\}", stderr or "", re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except ValueError:
        return None


def _ffmpeg_loudnorm(audio, sample_rate, target_lufs, peak_db):
    """Two-pass EBU R128 normalisation; returns None when ffmpeg refuses."""
    import soundfile as sf

    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory(prefix="bilimix-loudnorm-") as folder:
        source = os.path.join(folder, "in.wav")
        target = os.path.join(folder, "out.wav")
        sf.write(source, np.asarray(audio, dtype=np.float32), sample_rate, subtype="FLOAT")
        base = f"loudnorm=I={target_lufs}:TP={peak_db}:LRA=7:print_format=json"
        first = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostats", "-i", source, "-af", base, "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
        measured = _parse_loudnorm_json(first.stderr)
        if not measured:
            return None
        def run(extra):
            chain = (f"loudnorm=I={target_lufs}:TP={peak_db}:LRA=7"
                     f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
                     f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
                     f":offset={measured['target_offset']}" + extra)
            second = subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", source,
                 "-af", chain, "-ar", str(int(sample_rate)), "-ac", "1",
                 "-c:a", "pcm_s16le", target],
                capture_output=True, text=True, timeout=120)
            if second.returncode != 0 or not os.path.isfile(target):
                return None
            normalized, out_rate = sf.read(target, dtype="float32")
            if int(out_rate) != int(sample_rate) or normalized.size == 0:
                return None
            return np.asarray(normalized, dtype=np.float32).reshape(-1)

        return run(":linear=true")


def _ffmpeg_gain_limiter(samples, sample_rate, target_lufs, peak_db, tolerance=0.25,
                         max_iterations=10):
    """Iterative gain + look-ahead limiter for quiet, high-crest takes.

    ffmpeg's linear loudnorm pass is capped by the true-peak ceiling: a quiet
    take with isolated spikes (typical of VoxCPM2 at low level) ends up far
    below the target. Raising the body and limiting the peaks reaches the
    target without clipping, so this pass runs only when needed.
    """
    import tempfile

    import soundfile as sf

    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory(prefix="bilimix-loudness-") as folder:
        source = os.path.join(folder, "in.wav")
        target = os.path.join(folder, "out.wav")
        sf.write(source, np.asarray(samples, dtype=np.float32), sample_rate, subtype="FLOAT")
        # Sit half a dB under the ceiling so inter-sample (true) peaks stay safe.
        ceiling = 10.0 ** ((peak_db - 0.5) / 20.0)
        start_lufs, _ = _measure(samples, sample_rate)
        gain = target_lufs - start_lufs
        best = None
        for _ in range(max_iterations):
            chain = (f"volume={gain:.2f}dB,alimiter=limit={ceiling:.4f}"
                     ":attack=5:release=60:level=disabled")
            run = subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", source,
                 "-af", chain, "-ar", str(int(sample_rate)), "-ac", "1",
                 "-c:a", "pcm_s16le", target],
                capture_output=True, text=True, timeout=120)
            if run.returncode != 0 or not os.path.isfile(target):
                return None
            out, out_rate = sf.read(target, dtype="float32")
            if int(out_rate) != int(sample_rate) or out.size == 0:
                return None
            out = np.asarray(out, dtype=np.float32).reshape(-1)
            out_lufs, _ = _measure(out, sample_rate)
            if best is None or abs(out_lufs - target_lufs) < abs(best[0] - target_lufs):
                best = (out_lufs, out.copy())
            if abs(out_lufs - target_lufs) <= tolerance:
                break
            gain += target_lufs - out_lufs
        return best[1] if best else None


def normalize_loudness(audio, sample_rate, target_lufs=DEFAULT_TARGET_LUFS,
                       peak_db=DEFAULT_PEAK_DB):
    """Normalise one waveform to ``target_lufs`` with a ``peak_db`` ceiling.

    Returns ``(audio, info)``. ``target_lufs=None`` disables the stage. The
    input is never mutated; ``info`` records the method and achieved levels.
    """
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    if target_lufs is None:
        return samples, None
    target_lufs = float(target_lufs)
    peak_db = float(peak_db)
    if samples.size < MIN_DURATION_SECONDS * sample_rate or not np.isfinite(samples).all():
        return samples, None
    input_lufs, input_peak = _measure(samples, sample_rate)
    if input_lufs <= -69.0:
        return samples, None

    output = None
    method = "ffmpeg_loudnorm"
    peak_limited = False
    try:
        output = _ffmpeg_loudnorm(samples, sample_rate, target_lufs, peak_db)
        if output is not None:
            measured_lufs, measured_peak = _measure(output, sample_rate)
            if (abs(measured_lufs - target_lufs) > 0.8
                    or measured_peak > peak_db + 0.6):
                limited = _ffmpeg_gain_limiter(samples, sample_rate, target_lufs, peak_db)
                if limited is not None:
                    output, method, peak_limited = limited, "ffmpeg_gain_limiter", True
    except (OSError, subprocess.SubprocessError, ValueError):
        output = None
    if output is None:
        method = "k_weighted_gain"
        gain = 10.0 ** ((target_lufs - input_lufs) / 20.0)
        output = samples.astype(np.float64) * gain
        ceiling = 10.0 ** (peak_db / 20.0)
        peak = float(np.max(np.abs(output))) if output.size else 0.0
        if peak > ceiling:
            output *= ceiling / peak
            peak_limited = True
        output = output.astype(np.float32)

    output_lufs, output_peak = _measure(output, sample_rate)
    info = {
        "method": method,
        "target_lufs": round(target_lufs, 2),
        "target_peak_db": round(peak_db, 2),
        "input_lufs": round(float(input_lufs), 2),
        "input_peak_db": round(float(input_peak), 2),
        "output_lufs": round(float(output_lufs), 2),
        "output_peak_db": round(float(output_peak), 2),
        "gain_db": round(float(output_lufs - input_lufs), 2),
        "peak_limited": peak_limited,
    }
    return np.asarray(output, dtype=np.float32), info
