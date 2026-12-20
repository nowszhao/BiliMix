# 安装与配置

## 客户端

Python 3.10+；SDK 通过 `python -m pip install ./sdk` 安装。`bmx` 与 `python -m bilimix_cli` 等价。下载 URL 时另装 yt-dlp/FFmpeg；已有 MP4 可直接上传。客户端无需模型或 HF token。

`python scripts/install_skills.py --destination <Agent技能目录>` 安装统一 Skill；加 `--update` 替换为当前源码并移除两个旧 Skill。Skill 的脚本路径以实际安装位置为准，工作文件写入独立工作目录。

服务地址优先级：`--server` → `BILIMIX_SERVER` → 保存的地址 → `http://localhost:5000`。客户端配置根目录默认 `~/.bilimix`，可由 `BILIMIX_HOME` 指定。

| 文件 | 用途 |
|---|---|
| `config.json` | 服务地址 |
| `sessions/<服务标识>.json` | 该服务器的登录会话，权限 0600 |

```text
bmx --server <服务URL> auth status
bmx --server <服务URL> auth login --username <用户名> --password <密码>
```

公开 YouTube 默认不读取浏览器 cookies。需要登录时明确选择 `--cookies-browser` 或 `--cookies-file`。`check_env.py` 生成的 `yt_env.json` 保存本机工具位置，换电脑后重新生成；`--install-missing` 可安装独立工具环境。

## 模型服务器

服务端目标环境为 Linux x86_64、Python 3.10。`setup.sh` 安装系统工具、Python 依赖与 TTS 源码；语音依赖统一由 `constraints-speech.txt` 约束。需要 FFmpeg 7+ 的 libx264、libass、drawtext 与文件式 filter_complex 支持，另需 FFprobe 和中文字体。

```text
./setup.sh
conda activate bilimix
python -m pip check
python scripts/doctor.py --scope server
python services/web_app.py 5000
```

HF 模型需下载权限；完整模型缓存可离线加载。GPU 型号与驱动应匹配所安装的 Torch/CUDA 运行时。

## 服务端配置

| 文件 | 职责 |
|---|---|
| `core/config.py` | 随源码分发的默认值 |
| `core/config_local.py` | 机器专用模型路径、解释器与部署参数，可从 `.example.py` 模板创建 |
| `data/settings.json` | Web 设置的持久化值，默认权限 0600 |
| 服务管理器的环境文件 | `HF_TOKEN` 等凭据和进程环境 |

加载顺序为默认值 → `config_local.py` → `settings.json`。Web 设置只接受已定义字段和类型，原子保存；源码和机器配置不被 Web 改写。ASR/TTS 路径的显式环境变量在配置加载后生效。

| 环境变量 | 用途 |
|---|---|
| `BILIMIX_DATA_DIR` | 数据根目录，默认仓库 `data/` |
| `BILIMIX_SETTINGS_FILE` | Web 设置 JSON，默认数据目录下 `settings.json` |
| `BILIMIX_HOST` / `BILIMIX_PORT` | 监听地址/默认端口；启动命令端口优先 |
| `BILIMIX_ASR_PYTHON` | ASR/人物分析运行时 |
| `BILIMIX_WHISPERX_BIN` | WhisperX 命令 |
| `BILIMIX_TTS_PYTHON` / `BILIMIX_TTS_ROOT` | TTS 解释器/源码目录 |
| `HF_TOKEN` | 受限模型访问凭据 |
| `HF_HOME` / `HF_HUB_CACHE` / `XDG_CACHE_HOME` | 模型缓存位置 |

`config_local.py`、`settings.json`、凭据文件与客户端会话不随发布包分发。`doctor.py` 只检查能力，不下载模型或创建配音任务；凭据检查只输出是否配置。

任务调度由单个服务进程持有，HTTP 请求可使用多个线程。不要增加多个 WSGI worker，否则各进程将各自启动模型任务。通过 `services.web_app.create_app()` 构建应用时不会启动后台刷新；自定义启动器须在接收请求前显式调用 `services.bootstrap.start_runtime()`。

## systemd 示例

将下列路径替换成实际部署目录与解释器。环境文件由部署者创建并设为 0600。

```ini
[Unit]
Description=BiliMix
After=network.target

[Service]
WorkingDirectory=/srv/BiliMix
ExecStart=/srv/bilimix-env/bin/python services/web_app.py 5000
EnvironmentFile=/etc/bilimix/service.env
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## 发布

在 Python 3.10+ 构建环境执行：

```text
python -m pip install ./sdk setuptools wheel
python -m pytest tests -q
python scripts/release.py --output dist
```

构建会检查共享字幕布局、生成 SDK wheel、Skill ZIP 和完整源码，写出版本与 SHA256 清单。成功后发布目录整体替换，仅保留当前发布内容；构建失败保留现有发布目录。

当前统一 Skill 是 `nows-ytb-dubbing`。只安装 Skill ZIP 时可直接运行其中的 `scripts/workflow.py setup --workdir <项目目录>`，使用随包轻量 SDK wheel 初始化隔离客户端环境，无须在另一台电脑上寻找 BiliMix 源码路径。随后按 SKILL.md 的单一入口完成 FULL、精翻和配音。setup 安装客户端工具；它不在服务端部署模型或重启服务。

## VoxCPM2 可选后端

VoxCPM2 是零样本中文克隆后端，按说话人参考音频生成中文，不需要 Confucius 的跨语言续写。**仅支持 Linux CPU**；Apple Silicon 的 MPS bf16 精度会产出乱码，Mac 本机不要用于真实合成。

在已装好 torch 的独立环境中执行：

```bash
/opt/bilimix/venvs/voxcpm/bin/python -m pip install -r requirements-voxcpm.txt
```

通过配置切换（Web 设置或环境变量）：

```ini
TTS_ENGINE=voxcpm
BILIMIX_VOXCPM_PYTHON=/opt/bilimix/venvs/voxcpm/bin/python
BILIMIX_VOXCPM_MODEL=openbmb/VoxCPM2
```

单进程约 9GB 内存，`VOXCPM_NUM_WORKERS` 建议设为 2（30GB 内存机器开 3 个会打满）。模型权重默认从 Hugging Face 拉取，也可把 `VOXCPM_MODEL` 指向本地权重目录；更换 worker 源码、语速策略或模型目录都会改变合成缓存身份。

VoxCPM2 的中文语速实测约 5.5–6.8 字/秒，因此该后端使用独立的语速阈值（`VOXCPM_TARGET_CPS` / `VOXCPM_SOFT_CPS`），不会触发 Confucius 的 4.8 字/秒重试策略。对 1–3 字极短话语会生成三个候选并按自然短答时长择优，属于声学筛查，正式交付仍需 ASR 回译与人工听审。

音色与响度由下面几个配置控制（都在 `core/config.py`，可用 `config_local.py` 覆盖）：

| 配置 | 默认 | 作用 |
| --- | --- | --- |
| `VOXCPM_SEED_POLICY` | `voice` | `voice`：种子池只绑定参考音频，同一音色的每句共用稳定噪声位；`text`：旧行为，种子随句子文本变化，逐句音色会漂 |
| `VOXCPM_VOICE_SLOTS` | `1` | 非同步链路（配音等）每句候选数；1 只生成一条，不增加耗时 |
| `TTS_SYNC_CANDIDATES` | `3` | 同步接口候选数：生成多条合格候选，用项目同款 pyannote 说话人嵌入挑与参考最接近的一条 |
| `VOXCPM_AUTO_REF_TEXT` | `true` | 未给 `ref_text` 且未用 `style` 时，自动转写参考音频一次并缓存，启用“参考音频 + 逐字转写”的续写克隆（跨句、跨语种音色最稳） |
| `VOXCPM_LOUDNESS_LUFS` / `VOXCPM_LOUDNESS_PEAK` | `-16.0` / `-1.5` | 每条产物写入前的响度归一目标（EBU R128 LUFS / dBTP），设为 `None` 关闭 |
| `TTS_STYLE_CFG_VALUE` | `2.4` | 带 `style` 时抬高的引导强度；过高会把克隆音色带偏 |
| `TTS_VOICE_MATCH_MIN` | `0.55` | 候选相似度阈值，低于它会在 `voice_match.below_minimum` 标记 |
| `TTS_STYLE_IDENTITY_FALLBACK` | `true` | 带 `style` 时若最佳候选仍低于阈值，自动丢弃指令重合成（`style_warning=voice_identity_fallback`）；设为 `false` 则保留语气指令并只做标记 |

种子策略、候选数、响度目标都进入合成参数与任务身份，修改后旧缓存自动失效。同步接口在响应里返回 `voice_slots` 与 `voice_match`（各候选相似度、最终槽位、是否改写）；嵌入模型不可耗时退回语速候选并在 `voice_match` 中说明，不会让请求失败。

默认的 VoxCPM2 合成走“参考音频 + 逐字转写”的续写克隆（`reference.clone_mode=prompt+reference`）：第一次用某段参考音频时自动做一次 ASR（语种自动识别），转写缓存在 `data/ref_transcripts/<sha256>.json`，后续请求直接复用；`reference.transcript_source` 会标明来源（`request` / `transcribed` / `cached` / `unavailable`）。实测这条路径的跨句说话人相似度（中文 0.875、英文 0.73）和亮度都优于仅参考克隆。若请求带 `style`，仍走仅参考克隆（续写克隆会忽略语气指令），并保留音色候选回退。

装好后用同步接口做一次真实回环（一次调用返回音频，可同时取逐词时间）：

```text
bmx --server <服务URL> tts say --ref-audio reference.wav --text "这是一次安装验证。" --with-words -o out.wav
```

首次调用包含模型加载和中文对齐模型下载，耗时明显长于后续请求；相同输入再次提交会命中缓存并秒级返回。`--ref-text`（参考转写续写克隆）与 `--style`（语气指令）只在 VoxCPM2 后端可用，其它引擎会显式拒绝而不是静默忽略。

`style` 是模型的条件前缀，不是硬开关：同一指令有时会被当成正文朗读。带指令的请求会自动把引导强度从部署默认的 2.0 提升到 `TTS_STYLE_CFG_VALUE`（默认 2.4），否则指令对韵律几乎没有影响；提升只作用于该次请求，不修改部署配置。服务端因此在返回前做一次回读校验，发现指令出现在识别文本里就丢弃该音频、改用无指令重合成，并在响应里标记 `style_applied=false`、`style_warning=instruction_spoken_by_engine`。这会多花一次 ASR（以及必要时一次重合成），属于正确性成本。
