# ThaiCue · 泰语电商字幕工具

v0.2.0。面向**泰语电商带货、美妆个护视频与直播切片**的本地化中↔泰双向字幕核对、实时翻译与口播文案工具（Agent Skill + Chrome/Edge 极简插件）。核心的模拟样例和字幕读写只依赖 Python 3.11+ 标准库。Windows 小样仅打包这部分，适合在没有 Python 的电脑上查看流程。

## 核心特点

- **中 ↔ 泰双向口播与字幕工作流（v0.2.0 新增）**：既支持**泰语视频/直播 → 中文双版 TXT**（`script.zh.txt` 纯口播文案 + `timeline.zh.txt` 带时间戳版），也支持**国内中文带货/科普视频 → 泰语口播双版 TXT**（`TC extract-audio` 抽轻音轨 + `--direction zh2th` 输出 `script.th.txt` 纯泰文口播与 `timeline.zh-th.txt` 中泰对照，支持女达人种草 `ค่ะ` / 男科普 `ครับ` 口吻切换，零新增模型体积）。

- **专为泰语电商高危错误防错**：自动识别个位到万位泰铢口语（如 `หนึ่งพันเก้าร้อยเก้าสิบเก้าบาท` ↔ `1999`），盯防双商品价格顺序颠倒、买赠（`แถม`）、包邮门槛（`ส่งฟรี + ถึงจะ`）、优惠券/折扣码、限时限量与否定条件（`ไม่รวม`），保护英文品牌原拼写、容量浓度与色号前导零（如 `01`）。
- **多源证据交叉核对，不静默改写原声**：支持本机语音听写（OpenThai 2.1 + VISAI 字符级强制对齐）、离线画面硬字幕 OCR、平台/内嵌/外挂字幕多路交叉比对与局部时间漂移对齐；口播与画面价签冲突自动标待核进校对表，争议数字不提前写进摘要。
- **本地离线优先、安全可回滚**：默认离线运行，视频留在本机；在线链接提取与远程翻译均需显式 `--allow-network`，自动拦截内网地址，API Key 仅走环境变量不落盘。内置 SQLite 版本化状态机，支持长视频 `resume` 断点续跑、手改原文自动单句重对齐及随时 `undo` 撤销。
- **从输入到交付一条龙**：支持本地视频/音频、公开 `https://` 链接、现成 SRT/VTT 与文件夹/链接清单容错批处理（`batch`）；标准交付三轨 SRT（泰/中/双语）+ 中文摘要报告 + CSV 校对表 + **纯口播文案 `script.zh.txt` 与带音轨时间戳版 `timeline.zh.txt`**；支持本机私有专业词表 `skills/thaicue/terms.local.csv`（自动在离线 Skill 与浏览器实时翻译双端生效），另支持一键导出结构化电商选品卡（`cards`）与软/硬字幕回写视频（`burn`）。
- **跨平台低门槛复用**：支持 Windows（CUDA / CPU）与 macOS（Apple Silicon `mps` 加速 + `tc.sh`）。内置 `bootstrap.py`，分享 `thaicue-skill.zip` 后只需在对话中安装，首次发视频经一次确认即可自动完成依赖安装、19 份模型下载与 SHA-256 校验，之后每次一句话直出。

## 试用

Windows 预览包请先完整解压至可写目录。双击 ThaiCue.exe 运行虚构样例。键入 A 并回车，模拟确认 199 泰铢。之后键入 U 并回车即可撤销。每次导出保存在程序同目录的 ThaiCue-results。也可将一个真实泰语 SRT 或 VTT 拖到程序上，输入 Y 确认仅字幕处理，再按提示提供中文 SRT 和摘要或回车跳过。Windows 包不含模型与 FFmpeg，仅模拟和字幕路径经过打包验证。

在项目根目录运行以下命令，示例使用 Windows PowerShell。Python 命令按本机实际环境选择。

```powershell
$tc = 'skills/thaicue/scripts/thaicue.py'
python $tc doctor
python $tc demo --out results
```

返回值的 result_ref 指向 results 下的交付目录。虚构口播的第 002 句说 199 泰铢，画面写 299，字幕整体晚了两秒。模拟输入涵盖英文品牌、维生素浓度、容量及包邮条件。输出包含三轨 SRT、中文报告和 CSV。模拟文字和时间来自内置数据，不涉及真实听写或翻译。

已明确选择保留原声时可以这样操作。用实际 job 值替换示例目录名。Windows 便携版用 `.\ThaiCue.exe` 替换 `python $tc`。

```powershell
python $tc status results/tc-xxxxxxxxxx
python $tc apply results/tc-xxxxxxxxxx --revision 1 --cue 002 --keep
python $tc undo results/tc-xxxxxxxxxx --revision 2
```

## 处理现有字幕

```powershell
python $tc subtitles original.th.srt --subtitle-only --out results
python $tc finish results/tc-xxxxxxxxxx --revision 1 --zh translation.zh.srt --summary summary.txt
```

输入 UTF-8 SRT 或 VTT，时间码须递增无交叠。这里只核对字幕，没有复听。没有译文时只出泰语 SRT、中文状态报告和校对表。第二步接受同时间码的中文稿和一句话摘要，可由校对者或经授权的智能体提供。另可用 `--terms terms.csv` 导入含「原词,别名,中文译名」三列的 UTF-8 词表。输出为版本化目录。任务库含明文证据，仅交付结果子目录。

只识别常见泰铢整数表达（支持个位至万位 `หมื่น`/`พัน`/`ร้อย`/`สิบ`）、显式数字及部分优惠、买赠（`แถม`）、限时限量和否定关键词。数字顺序改变、漏掉领券、买赠或包邮条件等情况可能触发待核。规则可能误报或漏报，不能保证语义相同。若核对译文时发现问题，请用 `apply 任务目录 --cue 002 --revision 2 --edit fix.json` 提供 UTF-8 JSON 修订。键名 th、zh 分别填写原文和译文，可另加 summary 填入重新核对的一句话摘要。真实音轨模式下修改 `th` 会自动触发 VISAI 单句强制重对齐（超出邻句边界或未全对齐时保守保留原时间并标待核）。每次改动先用 status 查询修订号。

## 一句话让 AI 安装（支持按需只装部分）

把本仓库链接或 `thaicue-skill.zip` 发给他人后，对方只需对自己的 AI 智能体（Codex / Claude Code / Antigravity 等）说：**「帮我安装 ThaiCue」**。AI 会先给出 3 个选项及对应场景，由用户按需选装：

1. **仅安装本地 Skill**：适合拿到本地泰语视频、直播切片、外挂字幕或视频链接后，发给 AI 集中识别、批量处理、导出双语字幕 / 中文摘要 / 术语校对表 / 选品卡或回写视频。
2. **仅安装浏览器实时翻译插件（Chrome / Edge）**：适合刷 TikTok / YouTube / Shopee 泰语短视频和直播时，在视频上方实时看泰中双语浮层、单视频循环不重翻、切视频自动折叠、滑回自动展开、电商关键信息随视频更新，勾选后一键【导出字幕.TXT】（免填 Token、点开即用，顶栏 `↻` 支持断线自愈重启）。
3. **两个都要（完整体验）**：共用同一套本地免费模型（OpenThai 泰语语音 + `HY-MT1.5-1.8B` / `nllb-600m` 轻量翻译，免装 Ollama、零 API 费用），只下载一份不重复占空间。

安装仅写入个人技能目录，先校验包内文件和运行环境，遇到同名目录停止（加 `--upgrade` 可平滑升级并保留本机配置）。支持 Windows（CUDA / CPU）、macOS（Apple Silicon MPS + `scripts/tc.sh`）与 Linux；macOS 可通过 `brew install uv ffmpeg yt-dlp tesseract tesseract-lang` 一行装齐前置工具。

首次使用时智能体会先展示初始化计划并征得一次确认，同意后自动完成隔离环境搭建、模型下载校验与免 Token 配对；若选装了浏览器插件，最后仅需用户在 `chrome://extensions/`（或 `edge://extensions/`）确认加载 `extension/` 目录即可开箱使用。

### 一句话快速更新版本

已安装过 ThaiCue 的用户，后续只需对自己的 AI 智能体说：**「更新 ThaiCue 版本」**，智能体会自动：
- **Git 仓库用户**：执行 `git pull --ff-only` 拉取最新代码；
- **独立 Skill 用户**：自动下载 GitHub `latest` Release 的 `thaicue-skill.zip` 并执行 `install.py --upgrade` 原地无损升级；
- **零数据丢失**：全程自动保留本机已下载的模型、免 Token 配对信息（`runtime.local.json` / `extension/config.local.json`）以及自定义专业词表（`terms.local.csv`），不重下模型、不丢配置；
- 若已装浏览器插件，点击 `chrome://extensions/` 刷新图标或插件顶栏 `↻` 即可立即生效。

```powershell
python -B skills/thaicue/scripts/install.py --host codex --dry-run
python -B skills/thaicue/scripts/install.py --host codex
# 已有安装时平滑升级并保留原 runtime.local.json 配置
python -B skills/thaicue/scripts/install.py --host codex --upgrade
```

构建干净的分发包（独立 Skill ZIP 或 Windows 便携版 `ThaiCue.exe`）：

```powershell
python tools/build_skill_zip.py --out dist/thaicue-skill.zip
python tools/build_windows_exe.py --dist dist --zip
```

Windows 没有系统 Python 且已安装 Codex 运行时时，可从解压的 Skill 目录运行以下命令。

```powershell
$py = Join-Path $HOME '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
& $py -B scripts/install.py --host codex
```

安装默认写入 ~/.codex/skills/thaicue，设置了 CODEX_HOME 时使用对应根目录。Claude Code 可改用 `--host claude` 安装到 ~/.claude/skills/thaicue。FFmpeg 不在 PATH 时可在首次安装命令后追加 `--ffmpeg-dir "本机已有的工具目录"`，该目录需同时包含 FFmpeg 和 FFprobe。工具位置只记录在本机的 runtime.local.json。移动工具后可设置 THAICUE_FFMPEG_DIR 指向新位置。安装目录不得直接当作分发包。

安装后在新对话输入「用 $thaicue 跑模拟样例，不下载权重」。具备 Skills 上传功能的 ChatGPT 客户端可尝试导入以 thaicue 文件夹为根的 ZIP。平台支持需逐一验证，云端会话不会因此取得本机访问能力。

## 从在线链接直接提取音轨或字幕

若本机已安装 `yt-dlp`（可通过 `THAICUE_YTDLP` 或安装时 `--ytdlp` 指定），并显式传入 `--allow-network`，可直接对公开 `https://` 视频链接执行探测、提取平台泰语字幕或下载音轨转写（默认拒绝内网/非 HTTPS 地址，且不绕过登录或验证码保护）：

```powershell
# 1. 先查看该链接是否有现成泰语字幕
python $tc inspect "https://example.com/video" --allow-network

# 2. 轻量路径：直接拉取平台泰语字幕初校（不下载视频，无需 4.36 GB 模型）
python $tc subtitles "https://example.com/video" --subtitle-only --allow-network --out results

# 3. 完整路径：下载音轨并在本机转写对齐（同时自动拉取平台泰语字幕参与价格/条件核对）
python $tc run "https://example.com/video" --allow-network --out results
```

若需要一并核对画面烧录价格条，可在 `run` 时追加 `--ocr --ocr-region bottom`（自动拉取含画面的视频流）。完成后用 `finish` 填入中文译文与摘要，或直接授权当前智能体读取产出的 `original.th.srt` 完成中文转译与交付。

## 一键自动翻译与批量处理

支持通过 OpenAI 兼容 `/chat/completions` 接口直接生成中文译文与摘要（零第三方依赖）：
- **本机离线模型**（Ollama `http://127.0.0.1:11434/v1`、LM Studio 等）：设置 `THAICUE_LLM_URL` 与 `THAICUE_LLM_MODEL`（或安装时通过 `--llm-url`、`--llm-model` 写入本机配置），无需 `--allow-network`。
- **远程 HTTPS API**（DeepSeek / OpenAI 等）：除上述两项外通过环境变量设置 `THAICUE_LLM_KEY`（绝不写入配置文件），并显式传入 `--allow-network`。

```powershell
# 一键提取并自动翻译出双语 SRT + 中文摘要 + 校对表
python $tc subtitles "https://example.com/video" --subtitle-only --allow-network --translate --out results

# 对已有未翻译任务补齐中文译文与摘要
python $tc translate results/tc-xxxxxxxxxx --revision 1

# 批量处理本地文件夹或 .txt 链接清单（单条失败不中断，自动产出 batch-report.zh.md）
python $tc batch ./clips_dir --translate --out results
python $tc batch urls.txt --subtitle-only --allow-network --translate --out results

# 导出结构化电商选品卡片（product-card.json + product-card.zh.md）
python $tc cards results/tc-xxxxxxxxxx

# 将校对好的双语/中文/泰语字幕封装（soft 无损）或压制（hard 硬字幕）回视频
python $tc burn results/tc-xxxxxxxxxx local.mp4 --out output.mp4 --track bilingual --mode soft
```

## 无需权重的内嵌字幕路径

有可切换文本轨的 MP4、MKV 可直接提取字幕，不需要消耗语音模型资源。先检查媒体轨道，再把以下示例中的 2 换成实际字幕流全局索引。

```powershell
python $tc inspect example.mp4
python $tc subtitles example.mp4 --embedded 2 --subtitle-only --out results
```

该路径不听音，不读取画面上的硬字幕。提取成功后可用 finish 组合译文与摘要。在 Codex 中也可直接说「用 $thaicue 提取这个视频的泰语内嵌文本字幕，允许当前对话读取提取的字幕并翻译，导出泰中双语字幕、摘要和校对表，不上传视频」。没有文本轨时，不能据此进行音轨转写；若本机已安装含 `tha` 语言包的离线 Tesseract 和 FFmpeg，可在明确同意仅字幕初校后使用 `python $tc subtitles example.mp4 --ocr --subtitle-only --out results` 提取画面硬字幕（可用 `--ocr-region bottom` 只扫下半屏）。

## 安装本地音轨识别

Skill 和源码版支持 OpenThai 转写、VISAI 强制对齐。Windows 便携演示包不包含推理环境。以下示例适合初次安装，使用 Windows x64、Python 3.12、uv、curl、FFmpeg 和 FFprobe。将路径改成本机位置。在源码根目录操作。先阅读两个模型的许可，模型文件共约 4.36 GB，另需依赖和缓存空间。只有显式传入 `--download` 才会下载模型。已有同一版本的文件会先核验，指纹异常则停止。

```powershell
$engine = 'D:\ThaiCue-engine'
$ffmpeg = 'D:\ffmpeg\bin'
uv venv "$engine/venv" --python 3.12
$python = "$engine/venv/Scripts/python.exe"
$rev = '0e972c61dd02bb498faddd049de19e304f999ffe'
curl.exe -fsSL --retry 3 -o "$engine/visai.zip" "https://codeload.github.com/visai-ai/visai-openspeech-inference-server/zip/$rev"
if ((Get-FileHash "$engine/visai.zip").Hash -ne 'ef1a0d85483b96957729f7b6ccd06df6af6f3bef81ab795ad9186a85b0d35532') { throw 'VISAI 运行库校验失败' }
Expand-Archive "$engine/visai.zip" "$engine/vendor"
uv pip install --python $python torch==2.9.1 transformers==4.57.6 numpy==2.3.5 onnxruntime==1.32.0 sentencepiece==0.2.3 soundfile==0.14.0 soxr==1.2.0 scipy==1.18.1 "$engine/vendor/visai-openspeech-inference-server-$rev"
& $python tools/fetch_models.py "$engine/models" --download
& $python skills/thaicue/scripts/install.py --host codex --models-dir "$engine/models" --ffmpeg-dir $ffmpeg
```

已装有本版 Skill 时可在当前 PowerShell 进程设置 THAICUE_PYTHON、THAICUE_MODELS、THAICUE_FFMPEG_DIR，分别指向解释器、模型根目录及媒体工具目录。首次安装时指定 `--models-dir` 会将当前 Python 和模型位置记入本机配置，Windows 的 tc.ps1 随后可直接运行。非 Windows 环境请直接用推理环境中的 Python 调用 thaicue.py。

```powershell
$tc = Join-Path $HOME '.codex/skills/thaicue/scripts/tc.ps1'
& $tc doctor --verify
& $tc inspect '本地视频.mp4'
& $tc run '本地视频.mp4' --audio 1 --out results
```

按 inspect 显示的全局轨道编号替换 1，多音轨时请明确选择。若有内嵌泰语文本轨，可追加 `--embedded 2`，外挂字幕可用 `--sub 参考.srt`。若本机已安装含 `tha` 语言包的离线 Tesseract（可通过 `THAICUE_TESSERACT` 或安装时 `--tesseract` 指定），还可追加 `--ocr`（配合可选 `--ocr-fps 1.0`、`--ocr-region bottom`）同步提取画面烧录价格条和促销文字参与证据比对。语音先独立听写，再与字幕/画面硬字幕核对。结果中的 `timing.visai_ctc` 统计采用 VISAI 时间的字幕条数，`timing.speech_fallback` 统计只能按语音段给出粗略边界的条数。后者会标记待核。输入「用 $thaicue 处理这个泰语视频，允许当前对话读取转写文字并翻译，导出泰中双语字幕、摘要和术语校对表，视频留在本地」可授权当前智能体完成中文部分。

- [OpenThai](https://huggingface.co/iapp/OpenThai2.1-ASR-Offline-20261212/tree/dc71e78f9f5b7e216bae785a13dab3f11266dda7) 使用模型仓库的预处理器、分词器、配置和 safetensors。请遵守 OpenThai Community License 1.1 及第三方声明。
- [VISAI](https://huggingface.co/VISAI-AI/visai-openspeech-offline-flash-preview/tree/3305a4c99d3a6d33aa0a28a1faa88b3fd78959f5) 需完整编码器、ctc_lp、spec.json、mel_stats.json、tokenizer.model。模型采用 CC BY-SA 4.0。还需要本机 Python 可导入[固定版本 speech_server](https://github.com/visai-ai/visai-openspeech-inference-server/tree/0e972c61dd02bb498faddd049de19e304f999ffe)、torch、transformers、numpy、onnxruntime 和 sentencepiece。预览包未包括这些依赖。
- 本机推理在每次转写前检查 19 份文件的 SHA-256，全程无需常驻服务器，并支持按分段写入 SQLite 断点；长视频中断后可用 `status 任务目录` 查看进度，并用 `resume 任务目录` 从未完成分段续跑。离线硬字幕 OCR 为可选能力，依赖本机 FFmpeg 与含 `tha` 语言包的 Tesseract，通过 `--ocr` 显式开启。自动翻译支持本机回环 OpenAI 兼容服务或显式 `--allow-network` 的远程 HTTPS 接口。语音切分支持自适应噪声底噪估计，字幕融合支持多锚点分段局部漂移插值。只运行 `doctor` 不能判断听写、OCR 或翻译质量。尚无云端复核或播放器控制。请勿把预览版用于无人复核的正式交付。

## 浏览器插件（实时翻译与字幕回顾）

仓库内的 [`extension/`](./extension/) 目录提供了 Chrome / Edge（Manifest V3）浏览器插件，配合本机 `thaicue serve` 服务即可在观看网页泰语直播或点播视频时实现：

- **视频双语字幕浮层**：实时捕获当前标签页音频（16kHz PCM + 轻量 VAD 切块，原声正常播放不静音），在视频上方叠加可拖动、兼容全屏的泰中双语字幕；
- **侧边栏实时回顾与点击跳转**：完整沉淀泰中双语时间轴，支持搜索、按「价格/促销/待核」筛选，**点击任意一句直接跳转视频对应秒数回看**；
- **电商关键信息速览 & 一键导出**：实时汇总泰铢价格与买赠/限时促销标签，支持导出 `bilingual.srt`、`review.zh.md`、`product-card.json`；
- **安全边界**：服务端仅监听 `127.0.0.1`，强制 Bearer Token 鉴权，CORS 仅放行浏览器扩展来源。

```powershell
# 启动本机实时服务（体验联调可加 --demo-asr；使用远程翻译 API 需显式加 --allow-network）
& .\skills\thaicue\scripts\tc.ps1 serve --demo-asr
```

随后在 `chrome://extensions/` 或 `edge://extensions/` 开启开发者模式并「加载已解压的扩展程序」选择 `extension/` 目录即可使用，详见 [`extension/README.md`](./extension/README.md)。

## 测试

`python -m unittest discover -s tests -v`。容器测试需要 FFmpeg、FFprobe 和 NumPy。测试使用合成音轨和虚构字幕，不读个人视频或下载模型。
