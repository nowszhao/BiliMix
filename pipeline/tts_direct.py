"""
独立 TTS 合成（不经翻译流水线）。

场景：给一段参考音频 + 一段（或多段）文本，直接用 Confucius4-TTS-CPU
做零样本声音克隆合成，不需要转录、翻译、混音等上游产物。

实现要点：
  - 复用 step3 的 worker 调度（子进程管理、超时、取消、并行分片、磁盘缓存），
    不重复实现任何 subprocess 逻辑；
  - 通过「伪 segment」把 (文本, 参考音频) 对喂给
    synthesize_sentences_with_confucius_tts，该函数在 ref_audio_map 完整时不依赖
    上游 segments / audio_path；
  - 同一合成策略下可复用已完成任务及逐句缓存。
"""
import hashlib
import os
import re
import subprocess

from core import config
from pipeline import tts_narration
from pipeline.dubbing_plan import canonical_hash
from pipeline.tts_cache import voxcpm_model_fingerprint
from pipeline.mixed_lang import build_speech_plan, splice_wavs
from pipeline.step3_tts_confucius import synthesize_sentences_with_confucius_tts

# Confucius4-TTS 支持的语种（见 confuciustts/utils/text_utils.py LANGUAGE_TOKEN_MAP）
SUPPORTED_LANGS = ("zh", "en", "ja", "ko")
# 中英混排专用：按语种切分后分别合成，再拼回一条音频
AUTO_LANG = "auto"
DEFAULT_LANG = "zh"

# 单次请求的文本条数与单条长度上限（防止误传超大文本拖垮远端）
MAX_TEXTS = 200
MAX_TEXT_CHARS = 5000
# 同步接口单条上限：等待发生在一次 HTTP 请求内，长文本必然超时
MAX_SYNC_TEXT_CHARS = 500
# 语气指令的校验协议版本。引擎可能把指令当正文朗读，校验或引导强度策略变化时
# 必须让旧的 style 任务失效；未使用 style 的任务身份不受影响。
STYLE_PROTOCOL = 2


PACE_MODES = ("normal", "slow", "word")


def apply_pace(text: str, lang: str, pace: str = "normal") -> str:
    """Turn a pace mode into the text that is actually synthesized.

    `slow` keeps the text and relies on tempo post-processing; `word` inserts
    separators so the engine pauses between words (English) or characters
    (Chinese). Inserted separators are not part of the reported timings, which
    are always aligned to the caller's original text.
    """
    if pace == "normal":
        return text
    if lang == "en":
        if pace == "word":
            return ", ".join(part for part in text.strip().split() if part)
        return text.strip()
    if pace == "word":
        return "，".join(ch for ch in text.strip() if ch.strip())
    return text.strip()


def _apply_tempo(path: str, tempo: float) -> str:
    """Slow the synthesized audio without changing pitch (rubberband, else atempo)."""
    tempo = float(tempo)
    if abs(tempo - 1.0) < 1e-3:
        return path
    directory = os.path.dirname(path)
    base = os.path.splitext(os.path.basename(path))[0]
    target = os.path.join(directory, f"{base}.tempo{int(round(tempo * 100))}.wav")
    if os.path.isfile(target):
        return target
    temporary = target + ".part.wav"
    for filter_name in (f"rubberband=tempo={tempo}", f"atempo={tempo}"):
        result = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", path,
             "-filter:a", filter_name, temporary],
            capture_output=True, text=True, timeout=300)
        if result.returncode == 0 and os.path.isfile(temporary):
            os.replace(temporary, target)
            return target
    if os.path.exists(temporary):
        os.unlink(temporary)
    raise RuntimeError(f"ffmpeg tempo {tempo}x failed")


def build_job_id(ref_audio: str, texts: list, lang: str, ref_text: str = "",
                 include_words: bool = False, style: str = "",
                 cfg_value: float = None, pace: str = "normal",
                 tempo: float = 1.0, voice_slots: int = None) -> str:
    """按参考路径、文本列表、语种、参考转写、风格指令和合成策略标识任务。

    可选能力只在开启时进入身份，未使用这些能力的既有任务 ID 保持不变。
    """
    identity = [os.path.abspath(ref_audio), texts, lang, tts_narration.POLICY_VERSION]
    if ref_text:
        identity.append(["ref_text", ref_text])
    if include_words:
        identity.append(["include_words", True])
    if style:
        identity.append(["style", style])
        identity.append(["style_protocol", STYLE_PROTOCOL])
    if cfg_value is not None:
        # 引导强度直接改变波形，必须进入身份，否则会复用另一个强度的结果
        identity.append(["cfg_value", float(cfg_value)])
    if pace != "normal":
        identity.append(["pace", pace])
    if tempo is not None and abs(float(tempo) - 1.0) > 1e-3:
        # 变速直接改变产物长度，必须进入身份
        identity.append(["tempo", float(tempo)])
    engine = getattr(config, "TTS_ENGINE", "confucius-tts")
    if engine == "voxcpm":
        script = os.path.join(config.BASE_DIR, "workers", "voxcpm_worker.py")
        identity.extend([
            engine,
            voxcpm_model_fingerprint(script, config.VOXCPM_MODEL, metadata_only=True),
            getattr(config, "VOXCPM_PYTHON", ""),
            getattr(config, "VOXCPM_CFG_VALUE", 2.0),
            getattr(config, "VOXCPM_INFERENCE_TIMESTEPS", 10),
            # Voice policy, candidate count and loudness change the waveform
            # without touching the weights, so they belong to the job identity.
            ["seed_policy", getattr(config, "VOXCPM_SEED_POLICY", "voice")],
            ["voice_slots", int(voice_slots if voice_slots is not None
                                else getattr(config, "VOXCPM_VOICE_SLOTS", 1))],
            ["loudness", getattr(config, "VOXCPM_LOUDNESS_LUFS", -16.0),
             getattr(config, "VOXCPM_LOUDNESS_PEAK", -1.5)],
            # Which take is delivered (similarity threshold and the identity
            # fallback for style) is part of the task result, not a detail.
            ["voice_match", getattr(config, "TTS_VOICE_MATCH_MIN", 0.55),
             bool(getattr(config, "TTS_STYLE_IDENTITY_FALLBACK", True))],
        ])
    return "tts_" + canonical_hash(identity)[:12]


def get_job_dir(job_id: str) -> str:
    """返回 job 的产物目录（位于 RESULT_DIR 之下，可经 /api/audio 下载）。"""
    return os.path.join(config.TTS_JOB_DIR, job_id)


def validate_texts(texts) -> list:
    """校验并规范化文本列表，返回去除首尾空白的文本列表。

    非法输入抛 ValueError（由 API 层转成 400）。
    """
    if not isinstance(texts, (list, tuple)):
        raise ValueError("texts 必须是数组")
    cleaned = []
    for item in texts:
        if not isinstance(item, str):
            raise ValueError("texts 中的每一项都必须是字符串")
        text = item.strip()
        if not text:
            continue
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"单条文本超过 {MAX_TEXT_CHARS} 字符上限")
        cleaned.append(text)
    if not cleaned:
        raise ValueError("没有有效的文本（不能为空）")
    if len(cleaned) > MAX_TEXTS:
        raise ValueError(f"单次最多合成 {MAX_TEXTS} 条文本，当前 {len(cleaned)} 条")
    return cleaned


def validate_lang(lang: str) -> str:
    """校验语种，非法值抛 ValueError。"""
    lang = (lang or DEFAULT_LANG).strip().lower()
    if lang == AUTO_LANG:
        return lang
    if lang not in SUPPORTED_LANGS:
        raise ValueError(
            f"不支持的语种: {lang}，可选 {', '.join(SUPPORTED_LANGS)} 或 {AUTO_LANG}")
    return lang


_CJK_CHAR = re.compile(r"[\u3400-\u9fff]")


def _text_lang(text: str, lang: str) -> str:
    """Per-text language for pace handling; explicit lang wins over detection."""
    if lang in ("zh", "en", "ja", "ko"):
        return lang
    return "zh" if _CJK_CHAR.search(text or "") else "en"


def synthesize_texts(texts: list, ref_audio: str, job_id: str,
                     lang: str = DEFAULT_LANG, cancel_check=None,
                     progress_cb=None, ref_text: str = "", style: str = "",
                     cfg_value: float = None, pace: str = "normal",
                     tempo: float = 1.0, allowed_langs: list = None,
                     voice_slots: int = None) -> list:
    """用一段参考音频合成多段文本，返回有序的产物列表。

    Args:
        texts: 待合成文本列表（已校验）
        ref_audio: 服务端参考音频绝对路径（声音克隆的音色来源）
        job_id: 任务 ID，产物写入 data/results/tts/<job_id>/
        lang: 合成语种；传 "auto" 时按中英语种切分分别合成再拼回一条
        cancel_check: 终止检查回调
        progress_cb: 进度回调 (current, total)，current 为已完成片段数
        ref_text: 参考音频的逐字转写；非空且引擎支持时启用续写克隆
        style: 语气/节奏指令；非空且引擎支持时进入合成条件，不影响度量文本
        cfg_value: 覆盖本次合成的引导强度；None 沿用部署配置
        pace: normal/slow/word；word 在词或字之间插入停顿
        tempo: 合成后的变速倍率，1.0 表示不处理；0.75 表示慢 25%
        allowed_langs: 本次允许的语种；None 表示沿用 worker 的中文限定
        voice_slots: VoxCPM2 音色种子池的候选数；None 沿用部署配置

    Returns:
        [{"index": int, "text": str, "output_path": str, "part_count": int}, ...]

    Raises:
        InterruptedError: 被用户终止
        RuntimeError: 存在未能合成的条目
    """
    if not os.path.isfile(ref_audio):
        raise ValueError(f"参考音频不存在: {ref_audio}")

    job_dir = get_job_dir(job_id)
    os.makedirs(job_dir, exist_ok=True)

    # pace=word 只改送入引擎的文本，产物仍记录调用方的原文
    paced_texts = [apply_pace(text, _text_lang(text, lang), pace) for text in texts]

    # 按语种切分：lang="auto" 时一段文本可能拆成多个同语种片段
    items, groups = build_speech_plan(paced_texts, lang)
    if not items:
        raise ValueError("没有可合成的文本")

    segments = list(range(len(items)))
    translations = {i: items[i]["text"] for i in segments}
    ref_audio_map = {i: ref_audio for i in segments}
    seg_lang_map = {i: items[i]["lang"] for i in segments}
    ref_text_map = {i: ref_text for i in segments} if ref_text else {}
    style_map = {i: style for i in segments} if style else {}

    # segments / audio_path 在 ref_audio_map 完整时不会被使用，
    # 这里传占位值以复用句子级合成逻辑。
    tts_map = synthesize_sentences_with_confucius_tts(
        [], segments, translations, "", job_dir,
        ref_audio_map=ref_audio_map,
        cancel_check=cancel_check,
        progress_cb=progress_cb,
        task_id=job_id,
        lang="zh" if lang == AUTO_LANG else lang,
        seg_lang_map=seg_lang_map,
        ref_text_map=ref_text_map,
        style_map=style_map,
        cfg_value=cfg_value,
        allowed_langs=allowed_langs,
        voice_slots=voice_slots,
    )

    outputs = []
    missing = []
    for group, text in enumerate(texts):
        parts = [tts_map.get(i, "") for i in groups.get(group, [])]
        if not parts or any(not p or not os.path.isfile(p) for p in parts):
            missing.append(group)
            continue

        if len(parts) == 1:
            output_path = parts[0]
        else:
            # 拼接文件名带上片段指纹，避免切分规则变化后误用旧的合并结果
            fingerprint = hashlib.md5(
                "|".join(os.path.basename(p) for p in parts).encode()
            ).hexdigest()[:12]
            output_path = os.path.join(
                job_dir, f"merged_{group:04d}_{fingerprint}.wav")
            if not os.path.isfile(output_path):
                splice_wavs(parts, output_path)

        outputs.append({"index": group, "text": text,
                        "output_path": output_path,
                        "part_count": len(parts)})

    if missing:
        raise RuntimeError(
            f"{len(missing)}/{len(texts)} 条文本合成失败（索引 {missing}）")

    if tempo and abs(float(tempo) - 1.0) > 1e-3:
        for output in outputs:
            output["output_path"] = _apply_tempo(output["output_path"], float(tempo))

    return outputs
