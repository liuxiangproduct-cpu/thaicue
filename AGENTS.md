# ThaiCue 协作指南

从这个文件所在的目录执行 Git 命令。先运行 `git status -sb` 和 `git log -1 --oneline`，确认当前分支与未提交的工作。新任务从已核对的基线建立独立分支。按文件暂存并运行 `git diff --cached --check`。保持发布标签不变，公开推送或发布前取得项目负责人的明确授权。

## 入口与数据边界

- [使用说明](README.md)和 [Skill](skills/thaicue/SKILL.md) 描述用户操作。离线入口为 [thaicue.py](skills/thaicue/scripts/thaicue.py)，[media.py](skills/thaicue/scripts/media.py) 连接 OpenThai 和 VISAI，[cues.py](skills/thaicue/scripts/cues.py) 处理证据与导出，[translate.py](skills/thaicue/scripts/translate.py) 选择翻译后端。
- [浏览器扩展](extension/README.md) 使用 [serve.py](skills/thaicue/scripts/serve.py) 和 [native_host.py](skills/thaicue/scripts/native_host.py)。本地服务只监听 `127.0.0.1`。测试使用模拟数据及临时端口，勿操作用户正在使用的直播会话。
- 用户素材、任务库、实时字幕、私人词表、配对令牌、实际运行配置、下载分片和模型权重仅保留在本机。检查暂存列表时也要排查自定义输出路径。未获授权时，不下载新权重、不上传内容、不执行在线翻译。
- 在 Studio 工作区内，评审与测试资料统一保存在同级的 `../docs/{product,design,tech,qa}/thaicue/`。继续开发前阅读 `../docs/qa/thaicue/QA.md` 的交接记录。单独克隆源码时，这些工作区文件由项目负责人另行提供。

## 验证与交付

在独立 Python 3.11+ 环境运行下列命令。完整容器测试需要 NumPy、FFmpeg 和 FFprobe。检查测试是否跳过。自检只反映当前解释器与配置，个人安装的 Skill 和仓库目录可能使用不同的环境。

```sh
python -B -m unittest discover -s tests -v
python -B skills/thaicue/scripts/thaicue.py doctor --verify
python -B tools/build_skill_zip.py
```

使用构建脚本的白名单生成 Skill 包。避免直接压缩个人安装目录。转写回归应分别检查无字幕、内嵌文本轨、外挂字幕、硬字幕和无对白音轨。记录时间回退、英文品牌、商品价格、优惠条件、字幕是否越界，以及译文与摘要的来源。模拟输入和真实口播分开报告。
