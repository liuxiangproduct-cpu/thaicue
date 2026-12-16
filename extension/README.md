# ThaiCue Live 浏览器插件（Chrome / Edge Manifest V3）

将本机 ThaiCue 引擎接入浏览器，在观看任意网页泰语直播或点播视频（TikTok、YouTube、Shopee 等）时提供：

- **视频双语字幕浮层**：Shadow DOM 隔离，支持拖动位置、全屏自适应、双语 / 仅中 / 仅泰 / 隐藏切换、字号调节；
- **侧边栏实时字幕回顾**：记录完整泰中双语时间轴，**点击任意一条立即跳转视频回看**，支持泰/中关键词检索与「仅看价格/促销/待核」筛选；
- **电商关键信息速览卡**：自动提取并汇总价格（泰铢）、买赠（แถม）、限时限量等促销点；
- **零延迟页面字幕抓取**：若当前网页视频自带原生 `TextTrack` 字幕轨，可直接一键抓取并直译；
- **本地会话回顾与一键导出**：历史会话自动落盘在本机 SQLite，可随时切换回看或一键导出 `bilingual.srt`、`review.zh.md`、`product-card.json`。

## 快速上手（3 步）

### 1. 启动本机 ThaiCue 实时服务

仅监听 `127.0.0.1`，默认离线，音频不离本机：

```powershell
# 正式模式（需本机已部署 OpenThai ASR 模型，翻译使用 Ollama 或 --allow-network 远程 LLM）
& .\skills\thaicue\scripts\tc.ps1 serve

# 体验/联调模式（未下载 4.3GB 模型时，用内置泰语电商样例验证完整插件交互）
& .\skills\thaicue\scripts\tc.ps1 serve --demo-asr
```

macOS / Linux：

```bash
./skills/thaicue/scripts/tc.sh serve --demo-asr
```

启动后终端会打印一段 JSON，记下里面的 `port`（默认 `18765`）和 `token`：

```json
{"state": "serving", "host": "127.0.0.1", "port": 18765, "token": "..."}
```

> **本地免费翻译 4 级自动优先级（无需付费 API）**：
> 1. 显式配置的 `THAICUE_LLM_URL`（本机回环或加 `--allow-network` 的远程接口）；
> 2. **免 Ollama 本机轻量翻译模型**：用 `bootstrap.py --with-local-translator nllb-600m|hy-mt-1.8b|qwen2.5-3b --confirm-setup` 一键下载并直跑在 ThaiCue 现有 Python 环境；
> 3. **自动发现本机 Ollama**（`127.0.0.1:11434`，优先 `qwen2.5:7b` / `qwen2.5:3b`）；
> 4. **Chrome 内置端侧 `Translator` API 零配置兜底**：本机未装任何翻译模型时，插件自动调用浏览器端侧本地翻译并回写保存（支持导出双语 SRT）。

### 2. 在 Chrome / Edge 加载插件

1. 打开 `chrome://extensions/`（或 Edge 的 `edge://extensions/`）；
2. 打开右上角 **开发者模式**；
3. 点击 **加载已解压的扩展程序**，选择本仓库的 `extension/` 目录；
4. 点击浏览器工具栏里的 **ThaiCue Live** 图标，右侧会打开侧边栏。

### 3. 开箱即用（零粘贴 Token · 自动固定 ID 断线自愈）

1. `bootstrap.py --confirm-setup`（或 `thaicue serve`）会自动生成本机专属随机 Token 并同步写入 `extension/config.local.json`（已被 `.gitignore` 忽略，绝不上传），同时因为 `manifest.json` 内置固定公钥，所有电脑加载后的扩展 ID 均为固定的 `ohmhdikklhgbpjlgkldfkiidhmhnnbgp`，`bootstrap.py` 会自动完成 Chrome/Edge 用户级原生重启通道注册（无需管理员权限、无需手动提供扩展 ID）；
2. 加载完插件后点击浏览器工具栏的 **ThaiCue Live** 图标，侧边栏会**自动读取配置并直接绿灯「已连接」**，无需手动打开设置粘贴 Token；若本机服务意外关闭，点击顶栏 `↻` 即可一键自动拉起恢复；
3. 打开任意泰语 TikTok 视频或直播标签页 → 点一下右上角 ThaiCue 图标授权当前页 → 点击 **开始实时翻译当前视频**；
4. 单视频循环播放不重复翻译、切视频自动折叠、滑回原视频自动展开、电商关键信息随展开视频更新；勾选要导出的视频后点 **【导出字幕.TXT】** 即可带头排关键信息导出。
