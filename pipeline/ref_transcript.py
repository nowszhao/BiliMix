"""One-time verbatim transcript of a reference clip (continuation cloning).

VoxCPM2's "ultimate cloning" conditions on the reference audio *and* its
verbatim transcript (prompt_wav + prompt_text + reference_wav). Measured on the
project voice it keeps timbre and brightness markedly closer across sentences
and across languages than reference-only cloning, so the TTS endpoints use it
by default when the caller did not bring a transcript and is not asking for a
style instruction.

The transcript is produced once per reference recording with the project ASR
stack (language auto-detected) and cached by the reference's SHA256, so repeated
requests with the same clip pay no ASR cost.
"""
import json
import os
import re
import tempfile

from core import config
from core.files import atomic_json
from pipeline.dubbing_plan import file_sha256

SCHEMA_VERSION = 1
_CJK = re.compile(r"[\u3400-\u9fff]")


def cache_dir():
    return os.path.join(config.DATA_DIR, "ref_transcripts")


def cache_path(reference_sha256):
    return os.path.join(cache_dir(), reference_sha256[:32] + ".json")


def _read_cache(path, reference_sha256):
    try:
        with open(path, encoding="utf-8") as stream:
            record = json.load(stream)
    except (OSError, ValueError):
        return None
    if (record.get("schema_version") != SCHEMA_VERSION
            or record.get("reference_sha256") != reference_sha256):
        return None
    text = str(record.get("text") or "").strip()
    return text or None


def _transcribe(path):
    """Run the project ASR on the clip; returns (text, language)."""
    from pipeline.step1_transcribe import transcribe

    with tempfile.TemporaryDirectory(prefix="ref-transcript-") as work:
        result = transcribe(path, output_dir=work, diarize=False, language="auto")
    pieces = [str(segment.get("text") or "").strip()
              for segment in result.get("segments") or []]
    pieces = [piece for piece in pieces if piece]
    if not pieces:
        return "", ""
    joined = "".join(pieces) if any(_CJK.search(piece) for piece in pieces) \
        else " ".join(pieces)
    language = "zh" if _CJK.search(joined) else "en"
    return joined.strip(), language


def reference_transcript(ref_audio, ref_sha256=None):
    """Return ``(text, source)`` for one reference clip.

    ``source`` is ``"cached"``, ``"transcribed"`` or ``"unavailable"``. Failures
    never raise: the caller keeps the existing reference-only cloning path.
    """
    ref_sha = ref_sha256 or file_sha256(ref_audio)
    path = cache_path(ref_sha)
    cached = _read_cache(path, ref_sha)
    if cached:
        return cached, "cached"
    try:
        text, language = _transcribe(ref_audio)
    except Exception as error:  # ASR unavailable must not break synthesis
        print(f"[ref-transcript] 参考音频转写失败，保留仅参考克隆: {error}", flush=True)
        return "", "unavailable"
    text = (text or "").strip()
    if not text:
        return "", "unavailable"
    try:
        os.makedirs(cache_dir(), exist_ok=True)
        atomic_json(path, {
            "schema_version": SCHEMA_VERSION,
            "reference_sha256": ref_sha,
            "language": language,
            "text": text,
            "source": "asr",
        })
    except OSError as error:
        print(f"[ref-transcript] 转写缓存写入失败: {error}", flush=True)
    return text, "transcribed"
