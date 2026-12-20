"""
全局配置文件 - 英文播客生词替换工具
支持三种处理模式：
  - word_replace: 单词替换模式，将生词替换为中文 TTS
  - sentence_translate: 句子翻译模式，按比例均匀间隔选句，中英交替播放
  - smart_translate: 智能翻译模式（推荐），先识别生词，再整句翻译含生词的句子
"""
import os

# ========================
# 路径配置
# ========================
# BASE_DIR 指向项目根目录（core/ 的父目录）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 统一数据目录
DATA_DIR = os.path.abspath(os.path.expanduser(os.environ.get("BILIMIX_DATA_DIR", os.path.join(BASE_DIR, "data"))))
OUTPUT_DIR = os.path.join(DATA_DIR, "transcripts")
TTS_CACHE_DIR = os.path.join(DATA_DIR, "tts_cache")
RESULT_DIR = os.path.join(DATA_DIR, "results")
DOWNLOAD_DIR = os.path.join(DATA_DIR, "downloads")
# 独立 TTS 合成任务（bmx tts）的产物目录。
# 必须位于 RESULT_DIR 之下，这样 /api/audio/<路径> 才能直接提供下载。
TTS_JOB_DIR = os.path.join(RESULT_DIR, "tts")

# SQLite 数据库路径
DB_PATH = os.path.join(DATA_DIR, "bilimix.db")

# 自动确保数据目录存在
for _d in (DATA_DIR, OUTPUT_DIR, TTS_CACHE_DIR, RESULT_DIR, DOWNLOAD_DIR, TTS_JOB_DIR):
    os.makedirs(_d, exist_ok=True)

# ========================
# WhisperX 配置
# ========================
# whisperx 可执行文件路径（conda 环境中的绝对路径，避免 PATH 找不到）
WHISPERX_BIN = "whisperx"
WHISPERX_MODEL = "large-v3"
WHISPERX_DEVICE = "cpu"
WHISPERX_COMPUTE_TYPE = "int8"
WHISPERX_BATCH_SIZE = 10
WHISPERX_LANGUAGE = "en"
# CPU 推理线程数：whisperx 默认只用 4 个线程，多核机器应调大
# 建议设为物理核数或略少（留 1-2 核给系统），0 表示用 whisperx 默认值(4)
# 注意：超过物理核数收益递减，且会增加内存占用
WHISPERX_THREADS = 8

# --- WhisperX 说话人分离（Diarization）---
# 启用后每个 segment 会带 speaker 标签，用于精确匹配克隆音色
# 需要: conda 环境中安装 pyannote.audio
#       设置 HF_TOKEN 环境变量或下方 WHISPERX_HF_TOKEN
WHISPERX_DIARIZE = True
# HuggingFace Token（需同意 pyannote/speaker-diarization-community-1 模型协议）
# https://huggingface.co/pyannote/speaker-diarization-community-1
WHISPERX_HF_TOKEN = os.environ.get("HF_TOKEN", "")

# 在 core/config_local.py 或环境变量 HF_TOKEN 中设置你的 HF Token
# 最少说话人数（0=自动）
WHISPERX_MIN_SPEAKERS = 0
# 最多说话人数（0=自动）
WHISPERX_MAX_SPEAKERS = 0

# ========================
# Demucs 人声分离配置
# ========================
# demucs 子进程超时（秒）。CPU 推理长音频可能需要 20-40 分钟，默认 1800（30 分钟）。
# 可在 Web UI 设置中调整。超时后任务会跳过人声分离，使用原始音频继续转录。
DEMUCS_TIMEOUT = 1800

# ========================
# Ollama 配置
# ========================
OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_MODEL = "translategemma:12b"
# 生词识别时每批合并的句子数量（越大越快，但过大可能降低识别精度）
# 建议范围: 5~15，默认 8
LLM_BATCH_SIZE = 5
# 每次 LLM 调用最大输出 token 数
# qwen3.5 是推理模型，即使 think=False 仍可能输出大量推理 token
# 批量翻译多句时需更大额度，调小可降低单次响应时间但可能导致输出截断
LLM_NUM_PREDICT = 8192
# LLM 推理温度（0.0~1.0）
# 生词识别任务（JSON 输出）: 偏低更稳定，避免输出格式错误
# 翻译任务（口语地道性）: 偏高让译文更自然灵活，但过高会引入幻觉
LLM_IDENTIFY_TEMPERATURE = 0.3   # LLM 推理用
LLM_TRANSLATE_TEMPERATURE = 0.3

# ========================
# 难度等级配置
# ========================
# 支持: CET-4, CET-6, IELTS-6, IELTS-7, ADVANCED

# ========================
# TTS 配置
# ========================
TTS_ENGINE = "voxcpm"                # 默认 VoxCPM2；可改回 "confucius-tts"

# --- VoxCPM2 可选后端（零样本中文克隆）---
# 仅 Linux CPU 可用；Apple Silicon MPS 的 bf16 精度会产出乱码
VOXCPM_PYTHON = ""
VOXCPM_MODEL = "openbmb/VoxCPM2"    # HF repo id 或本地权重目录
VOXCPM_DEVICE = "cpu"
VOXCPM_CFG_VALUE = 2.0
VOXCPM_INFERENCE_TIMESTEPS = 10
VOXCPM_NUM_WORKERS = 2             # 单进程约 9GB，30GB 内存最多 2 个
VOXCPM_TARGET_CPS = 5.8            # 实测 VoxCPM2 中文语速
VOXCPM_SOFT_CPS = (4.2, 7.0)
# 音色一致性：voice = 种子池只绑定参考音频（同一音色所有句子共用稳定噪声位）；
# text = 旧行为（种子随句子文本变化，每句都是独立采样，音色会漂）
VOXCPM_SEED_POLICY = "voice"
# 非同步链路（配音等）每句的候选数；同步接口用 TTS_SYNC_CANDIDATES 覆盖
VOXCPM_VOICE_SLOTS = 1
# 未显式提供 ref_text 且未用 style 时，自动转写参考音频一次并缓存，走
# “参考音频 + 逐字转写”的续写克隆（跨句、跨语种音色比仅参考克隆更稳）
VOXCPM_AUTO_REF_TEXT = True
# 输出响度归一（EBU R128 综合响度 LUFS / 真峰值 dBTP）；LUFS=None 关闭
VOXCPM_LOUDNESS_LUFS = -16.0
VOXCPM_LOUDNESS_PEAK = -1.5
# 同步接口：同一次请求生成多颗候选，按说话人相似度挑最像参考的一条
TTS_SYNC_CANDIDATES = 3
TTS_VOICE_MATCH_MIN = 0.55
# 带 style 的候选都没有达到上面的相似度阈值时，自动丢弃指令重新合成（更保音色）
TTS_STYLE_IDENTITY_FALLBACK = True
# 带 style 指令时抬高的 CFG 引导强度（默认 2.0 下指令几乎无效）
TTS_STYLE_CFG_VALUE = 2.4

# --- Confucius4-TTS-CPU 配置（零样本多语言 TTS） ---
# Confucius4-TTS-CPU 项目根目录路径
# 默认在 BiliMix 同级目录下: ../Confucius4-TTS-CPU
CONFUCIUS4_TTS_ROOT = ""
# Confucius4-TTS-CPU 使用的 Python 解释器（需已安装 torch/transformers 等依赖）
# 留空则使用当前 Python 解释器 (sys.executable)
CONFUCIUS4_TTS_PYTHON = ""
# 推理设备: "cpu" 或 "cuda"
CONFUCIUS4_TTS_DEVICE = "cpu"
# 单条 TTS 合成超时（秒），CPU 推理较慢，长句可能需要 60-120s
CONFUCIUS4_TTS_PER_JOB_TIMEOUT = 6000
# T2S 采样温度（0.0~1.0），越高输出越多样，越低越稳定。语音风格不一致时调低
CONFUCIUS4_TTS_TEMPERATURE = 0.3
# 核采样概率阈值
CONFUCIUS4_TTS_TOP_P = 0.5
# Top-k 采样参数（0 表示不限制）
CONFUCIUS4_TTS_TOP_K = 0
# 束搜索宽度（引擎仍启用采样；Worker 按文本与参考固定种子并检查节奏）
CONFUCIUS4_TTS_NUM_BEAMS = 1
# 重复惩罚系数（越高重复越少）
CONFUCIUS4_TTS_REPETITION_PENALTY = 1.2
# 扩散步骤数（越高音质越好越稳定，50 平衡质量与速度）
CONFUCIUS4_TTS_N_TIMESTEPS = 50
# 无分类器引导强度（越高越紧跟参考音频的语速/音量风格）
CONFUCIUS4_TTS_INFERENCE_CFG_RATE = 0.9
# 并行 Worker 数量（利用多核并行合成，1 = 串行，建议 2-3）
CONFUCIUS4_TTS_NUM_WORKERS = 4

# 同一人物固定参考由源人物分析选择，合格连续语音范围为 2–10 秒。
# ffmpeg 提取参考音频子进程超时（秒）
REF_EXTRACT_TIMEOUT = 120

# ========================
# 相邻词合并配置
# ========================
# 相邻替换点之间的最大间隔时间（秒）
# 如果两个替换点间隔小于此值，则认为它们紧挨着，会合并成一句话一起合成 TTS
# 设置为 0.0 表示只合并真正无间隔的相邻词，建议 0.0~0.3
ADJACENT_MERGE_GAP = 0.12

# ========================
# TTS 合成文本格式配置
# ========================
# 合成文本格式: "mixed" 或 "chinese_only"
#   "mixed": 英文+中文混合格式，如 "villain，反派"（推荐，语调更连贯，音色更一致）
#   "chinese_only": 纯中文格式，如 "反派"（旧模式）
TTS_TEXT_FORMAT = "chinese_only"

# ========================
# ========================
#   "word_replace": 识别生词，在原音频中将生词替换为中文TTS
#   "sentence_translate": 按比例均匀间隔选句，整句翻译，中英交替播放
#   "smart_translate": （推荐）先识别生词，再将含生词的句子整句翻译替换

# ========================
# 确认环节配置
# ========================
# 是否跳过确认环节（生词确认 / 翻译确认）
# True: 自动跳过确认，直接用 AI 识别/翻译结果继续处理（默认）
# False: 暂停等待用户在 Web 页面上手动确认后再继续
SKIP_CONFIRMATION = True

# ========================
# 智能翻译模式配置 (仅 smart_translate 模式生效)
# ========================
# 最大翻译句子占比上限: 0.0 ~ 1.0（安全阀）
# 当含生词的句子超过此比例时，优先选择生词密度最高的句子
# 例如：0.7 表示最多翻译 70% 的句子，避免几乎全篇翻译失去练听力意义

# ========================
# 句子翻译模式配置 (仅 sentence_translate 模式生效)
# ========================
# 中文句子替换占比: 0.0 ~ 1.0
#   1.0 = 每句英文都替换为中文翻译（纯中文）
#   0.5 = 每隔一句替换为中文（英文→中文→英文→中文交替）
#   0.33 = 每三句替换一句为中文
#   0.0 = 不替换（纯英文原声）
# 效果：被选中的句子用中文TTS替换英文原声，形成中英交替讲述
SENTENCE_CN_RATIO = 1.0
# 句子之间的静音间隔（毫秒），中英交替模式使用
SENTENCE_GAP_MS = 400
# 全翻译模式（100%）句间静音间隔（毫秒）
# 全翻译时所有句子都是中文 TTS，用短间隔保证连贯性
SENTENCE_FULL_GAP_MS = 250
# 中文翻译 TTS 是否克隆原声（否则用默认中文语音）
SENTENCE_TTS_VOICE_CLONE = True

# ========================
# 登录认证配置
# ========================
# 是否启用登录认证（False 则所有人可直接访问，无需登录）
AUTH_ENABLED = False
# 登录用户名
AUTH_USERNAME = "admin"
# 登录密码（明文存储在配置文件中，部署时请修改为强密码）
AUTH_PASSWORD = "bilimix2024"
# Flask session 密钥（用于加密 cookie，建议修改为随机字符串）
SECRET_KEY = "bilimix-secret-key-change-me"

# ========================
# 音频处理配置
# ========================
# 输出音频格式
OUTPUT_FORMAT = "mp3"
# 输出音频比特率
OUTPUT_BITRATE = "192k"
# 默认只输出配音人声；需要背景音乐/环境音时显式开启（需人声分离）
# 可在 Web 设置页面修改，新建任务时作为 BGM 选项的默认值
KEEP_BGM = False
# TTS 音频目标响度（dBFS），统一所有句子的音量
TTS_TARGET_DBFS = -20.0
# 句间固定间隙（毫秒），保证相邻句子不粘连又有呼吸感（mixer 内部默认值）
MIXER_DEFAULT_GAP_MS = 150
# 句首/句尾淡入淡出（毫秒），平滑音色衔接
MIXER_FADE_MS = 10
# 背景音混入时的音量调整（dB，负值=降低音量）
MIXER_BGM_GAIN_DB = -10.0

# --- 动态范围处理（compressor / limiter）---
# TTS 目标响度（LUFS），ITU-R BS.1770 标准，替代 dBFS RMS
# -23 LUFS = EBU R128 广播标准，适合语音内容
TTS_TARGET_LUFS = -23.0
# Compressor 阈值（dB），高于此值的信号被压缩
COMPRESSOR_THRESHOLD_DB = -18.0
# Compressor 压缩比，2.0 表示每 2dB 输入 → 1dB 输出
COMPRESSOR_RATIO = 2.0
# Compressor 起音时间（ms）
COMPRESSOR_ATTACK_MS = 5.0
# Compressor 释放时间（ms）
COMPRESSOR_RELEASE_MS = 50.0
# Limiter 硬限幅阈值（dBFS），削掉超出此值的爆音峰值
LIMITER_THRESHOLD_DB = -1.0

# 订阅自动刷新间隔（分钟），0 表示禁用
SUBSCRIPTION_REFRESH_INTERVAL_MINUTES = 60

# 动态句间间隙：基于原始音频 inter-segment gap 的硬限制
# 是否启用动态间隙（False 则回退到 SENTENCE_GAP_MS / SENTENCE_FULL_GAP_MS）
DYNAMIC_GAP_ENABLED = True
# 句间间隙至少保留原片长度：原片停顿里往往正在操作界面，压缩会让画面
# 以 3-10 倍速跳过，观感是「画面跑到别的地方了」。False 可回到旧的压缩行为。
PRESERVE_SOURCE_GAP = True
# 动态间隙最小毫秒数（防止抢话粘连感）
DYNAMIC_GAP_MIN_MS = 120
# 动态间隙最大毫秒数（防止过长停顿感）
DYNAMIC_GAP_MAX_MS = 1200

# ========================
# WhisperX 转录缺口补录配置
# ========================
# 触发缺口补录的最小间隙（秒）：相邻 segment 之间超过此值才检查是否漏检
TRANSCRIBE_GAP_MIN_SECONDS = 3.0
# 判定缺口内确实有语音内容的最小平均音量阈值（dBFS，越接近0越响）
TRANSCRIBE_GAP_VOICE_DBFS = -35.0

# ========================
# 视频组装配置
# ========================
# ffmpeg 编码线程数上限
FFMPEG_THREADS_CAP = 8
# 视频组装 ffmpeg 子进程超时（秒）
VIDEO_ASSEMBLE_TIMEOUT = 14400
# libx264 编码预设（控制编码速度/压缩比权衡）
# veryfast: 极快编码，适合长视频
# medium:   默认，平衡速度与压缩率
VIDEO_X264_PRESET = "veryfast"
# 输出视频比特率
VIDEO_BITRATE = "1500k"
# 输出音频比特率
VIDEO_AUDIO_BITRATE = "128k"
# 输出音频采样率
VIDEO_AUDIO_SAMPLE_RATE = 44100
# 输出音频声道数
VIDEO_AUDIO_CHANNELS = 2
# 视频与混音时长差异容差（秒），差值在此范围内不做截断/延长
VIDEO_DURATION_TOLERANCE = 0.3

# ---- 分块并行模式（避免 ffmpeg concat filter 在大量 segment 时卡死） ----
# 当逐句变速的 TTS 句子数超过此阈值时，自动启用分块并行模式
# 设为 0 禁用分块模式
VIDEO_MAX_CONCAT_SEGMENTS = 200
# 每块包含的句子数（对应 ~2x filter chains）
VIDEO_BLOCK_SIZE = 50
# 并行处理的块数
VIDEO_BLOCK_WORKERS = 2
# 每块 ffmpeg 使用的编码线程数
VIDEO_BLOCK_FFMPEG_THREADS = 2

# ========================
# 视频水印配置
# ========================
# 是否启用水印
WATERMARK_ENABLED = True
# 水印文字内容
WATERMARK_TEXT = "BiliMix"
# 水印透明度 (0.0 ~ 1.0)
WATERMARK_OPACITY = 0.5
# 水印字体文件路径（留空 = 自动探测系统中文字体）
# drawtext 默认字体不含汉字字形，中文水印会渲染成空白，因此需要含 CJK 的字体
WATERMARK_FONT = ""

# ========================
# ASS 字幕样式配置
# ========================
# 默认视频高度（用于未探测到真实高度时的回退值）
ASS_DEFAULT_VIDEO_HEIGHT = 720
# 字幕字号范围 [min, max]
ASS_FONT_SIZE_MIN = 28
ASS_FONT_SIZE_MAX = 80
# 用户可自定义的字号安全边界（防止极端值导致渲染异常）
ASS_FONT_SIZE_USER_MIN = 14
ASS_FONT_SIZE_USER_MAX = 120
# 新建视频任务时「字幕字号」的默认值（px）
# 设为 -1 或 0 表示不指定，由视频高度自动计算
ASS_FONT_SIZE_DEFAULT = 38
# 底部边距最小值（字幕整体贴近底部，减少对画面的遮挡）
ASS_MARGIN_V_MIN = 20
# 底部边距比例（相对视频高度）
ASS_MARGIN_V_RATIO = 0.03
# 字幕左右边距（像素，居中留白，避免字幕贴边铺满画面）
ASS_MARGIN_LR = 30
# 英文字号相对中文的比例（英文明显小于中文，40px 中文对应 30px 英文）
ASS_EN_FONT_RATIO = 0.78
# 字幕字体：Light 字重，接近蓝光/影展字幕的轻盈感（服务端 Noto Sans CJK 支持 Light）
ASS_FONT_FAMILY = "Noto Sans CJK SC Light"
# 字幕描边宽度（支持小数；1.5px 在深色画面更干净，纯白底也不至于完全空心）
ASS_OUTLINE = 1.5
# 字幕背景：1=透明背景 + 描边/阴影（业界标准做法）；3=不透明黑框
ASS_BORDER_STYLE = 1
# 字幕阴影偏移；透明背景下用轻微阴影增强与亮背景的分离
ASS_SHADOW = 1
# 中英之间的间隔，相对字号的比例；0 表示单换行紧贴
ASS_GAP_RATIO = 0.16
# 字幕颜色（ASS 为 &HAABBGGRR&）：中文暖黄、英文浅灰，保持原有辨识度
ASS_CN_COLOR = "&H0000D7FF&"
ASS_EN_COLOR = "&H00E6E6E6&"

# Display-only subtitle budget; never split TTS to satisfy these limits.
ASS_MAX_LINES = 4
ASS_MAX_LANGUAGE_LINES = 2
# 0.27 而非 0.25：中英之间留一行小字号间隔，四行字幕需要约 26% 画面高度
ASS_MAX_HEIGHT_RATIO = 0.27

# ========================
# 本地配置覆盖（不影响服务端默认值）
# ========================
# 若存在 core/config_local.py，则用其覆盖上方所有变量。
# config_local.py 应加入 .gitignore，不提交到仓库。
try:
    from core.config_local import *  # noqa: F403, E402
except ImportError:
    pass

# Web preferences are data, not source edits; model paths/tokens stay in local
# config or environment. The whitelist is shared with the configuration API.
from core.settings_store import load_settings as _load_settings
SETTINGS_FILE = os.path.abspath(os.path.expanduser(os.environ.get(
    "BILIMIX_SETTINGS_FILE", os.path.join(DATA_DIR, "settings.json"))))
globals().update(_load_settings(SETTINGS_FILE))

# Explicit process settings take precedence over optional machine-local config.
for _env_name, _setting in {
    "BILIMIX_ASR_PYTHON":"WHISPERX_PYTHON",
    "BILIMIX_WHISPERX_BIN":"WHISPERX_BIN",
    "BILIMIX_TTS_PYTHON":"CONFUCIUS4_TTS_PYTHON",
    "BILIMIX_TTS_ROOT":"CONFUCIUS4_TTS_ROOT",
    "BILIMIX_VOXCPM_PYTHON":"VOXCPM_PYTHON",
    "BILIMIX_VOXCPM_MODEL":"VOXCPM_MODEL",
}.items():
    if os.environ.get(_env_name):
        globals()[_setting] = os.path.expanduser(os.environ[_env_name])
