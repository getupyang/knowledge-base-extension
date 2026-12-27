**中文** | [English](README_EN.md)

<p align="center">
  <img src="assets/icons/icon128.png" width="96" alt="Margin 图标" />
</p>

# Margin

**在网页上划线，就能问 AI。**

Margin 是一个本地优先的浏览器边注 AI。你在网页、论文、GitHub、日报或 AI 对话里划线评论，AI 会在页面右侧回答；批注、回复和记忆默认保存在你自己的电脑上。

[官网](https://get-margin.vercel.app) · [快速开始](#-快速开始) · [功能介绍](#-功能介绍) · [隐私政策与数据使用限制](PRIVACY.md) · [常见问题](#-常见问题)

---

## 为什么选择 Margin？

| 能力 | Margin | 普通 AI 聊天 | 传统笔记工具 |
| --- | --- | --- | --- |
| 在原文旁边提问 | ✅ | ❌ 需要复制粘贴 | 部分 |
| 网页自动成为聊天上下文 | ✅ | ❌ 需要重讲背景 | ❌ |
| 批注、回复、记忆默认本地保存 | ✅ | ❌ | 部分 |
| 支持让 AI 记住你的纠正和做事方式 | ✅ | 部分 | ❌ |
| 把追问沉淀成长期上下文 | ✅ | ❌ 容易留在单次对话里 | 部分 |
| 下次回答能接上你之前的判断 | ✅ | 部分，取决于平台记忆 | ❌ |
| 在记忆笔记本里回看证据和变化 | ✅ | ❌ | 部分 |
| 支持 macOS / Windows / WSL | ✅ | ✅ | ✅ |
| 可选 Notion 外部备份 | ✅ | ❌ | 部分 |
| 开源，可自己检查 | ✅ | ❌ | 部分 |

---

## 它解决什么问题？

今天和 AI 协作，最麻烦的不是模型不够聪明，而是上下文一直断：

- 看到一段话，要复制到聊天窗口。
- 问完一次，下次又要重讲背景。
- 灵感、反驳、纠正散落在不同工具里。
- AI 很会回答，但不一定记得你为什么在意。

Margin 的核心想法很简单：

**念头在哪里产生，AI 就应该在哪里接住它。**

你不用离开当前页面。划线、评论、提问，AI 直接带着原文上下文回答。之后这些评论和回复还能进入记忆笔记本，变成 AI 下次理解你的依据。

---

## 一分钟理解

1. 打开一篇你正在读的网页。
2. 划中一句让你停下来的话。
3. 写一句评论，记录你此刻的好奇、追问、或自己的判断和感受。
4. Margin 在右侧回复，并保存原文、你的评论和 AI 回复。
5. 之后 AI 回答相关问题时，可以带上这段背景，而不是让你重讲。

---

## 功能介绍

### 划线评论

选中文字，点「评注」，就能在划线旁直接写下「这段为什么重要？」。无论侧栏是否展开，都不用再点一次输入框。

点「发送」或按 **Cmd+Enter**（Windows 用 **Ctrl+Enter**），即可在侧栏查看评注。按 **Esc** 取消当前输入。同一页的不同划线可以分别留草稿，点回原划线就能续写。草稿只临时保留，刷新或离开页面前请先发送。

点击网页上的 Margin 按钮或已有评注的划线，也能打开当前标签页的 Chrome 侧栏。网页随可用宽度重新排版，收起侧栏后恢复。侧栏位置由 Chrome 设置决定，拖动分隔线可以调宽。如果浏览器无法打开原生侧栏，Margin 会在网页内显示评注。

发送新批注时，Margin 默认会请 AI 结合原文回复。只想做笔记时，在 Margin 弹窗关闭 **发送批注后自动请 AI 回复**。设置会保存在当前浏览器配置中，对已打开的网页也立即生效。关闭后仍可点击批注下的 **请 AI 回复**，或在已有对话中继续追问。

### 网页变成聊天上下文

Margin 不是把网页当成孤立笔记保存。你在哪段原文旁边提问，AI 就带着那句话、页面和你的评论回答。每个网页都能变成你和 AI 的现场对话。

### 记住你的方法

评论、纠正和追问是很强的个人信号。Margin 会把这些信号沉淀到本地记忆里，让 AI 逐渐知道：

- 你在研究什么问题
- 你喜欢什么解释方式
- 哪些判断是你反复强调的
- 哪些规则应该下次直接复用

### 记忆笔记本

本地知识浏览器默认运行在：

```text
http://localhost:8765/notebook/
```

你可以在这里回看批注、AI 回复、近期主题、项目上下文和逐步形成的工作习惯。

### 可选 Notion 备份

Notion 不是必需项。Margin 默认使用本地 SQLite。你可以选择把批注同步到自己的 Notion 数据库，作为外部备份或旧数据导入来源。

### 在其他 AI 客户端读取 Margin

[Margin MCP](margin_mcp/README.md) 提供只读工具。支持 MCP 的客户端可以查找当前本机库中的划线、批注和回复，也可以按时间浏览并读取完整对话。

---

## 备份与换电脑

macOS 可从 [GitHub 正式版本](https://github.com/getupyang/knowledge-base-extension/releases/latest) 下载 **Margin-1.0.2-mac.zip**。解压后打开 **安装或更新 Margin.command**。已通过 Chrome 网上应用店安装扩展的用户请选择「仅安装或更新引擎」，完成后直接打开工具栏里的 Margin，不必重复加载扩展。手动安装时，首次安装会打开引擎的固定安装目录，供 Chrome 加载扩展。更新时选择 Chrome 已加载的原 Margin 文件夹，再到 `chrome://extensions` 重新加载原扩展并刷新网页。这样可以保留原扩展 ID 和浏览器存储。若系统限制双击运行，可在终端进入解压目录，执行 `bash "安装或更新 Margin.command"`。安装需要网络、Git 和 Python 3.11 或更新版本。

**macOS 登录启动和故障恢复**（自 v1.0.1 起）

已从源码安装的用户拉取最新 main 后，在仓库根目录运行一次 `bash start.sh --enable-auto-start`，让 macOS 加载新的登录项。首次使用请先运行 `bash setup.sh` 并选择开启登录启动。之后，登录 macOS 会启动本地服务。阅读服务、Agent API 或 Worker 意外退出时会分别重启。阅读服务和 API 连续三次未通过响应检查也会重启。Worker 只检查进程状态，执行耗时任务不会触发超时重启。连续失败时会延长重试间隔。请勿用强制结束进程来停用服务。

在安装引擎的仓库根目录下运行以下命令即可管理后台服务。

- 查看状态用 `scripts/launch-agent-status`。
- 停止并关闭登录启动用 `scripts/uninstall-launch-agent`。之后更新会保留该选择，只为当前会话启动服务。
- 重新开启或重启用 `scripts/install-launch-agent`。

Windows 请继续使用 [Windows 安装说明](WINDOWS.md) 中的启动与停止命令。此版本的自动恢复仅适用于 macOS。

Margin 0.4.2 起，使用同版本的 Chrome 扩展和本地引擎。在工具栏打开 **Margin → 备份与恢复**。记忆笔记本首次打开时也提供 **从备份恢复**。

- **导出阅读记录**会保存一个 Markdown 文件，按文章收录划线、批注、用户问题、AI 回复、追问和时间。
- **导出完整备份**先显示可带走的数据，再保存一个 `.marginbackup` 文件。文件包含 SQLite 阅读记录和 Growth 历史、浏览器批注、独立划线与锚点，以及本机画像、项目上下文、习惯和思考整理。格式版本 1 附带逐项 SHA-256 校验清单。
- **从备份恢复**支持拖入文件或点选。查看记录数量与本机影响后，默认合并。需要覆盖时，另选替换并确认。完成后回到笔记本，刷新已打开的原网页查看划线。

恢复会暂停正在迁移的数据的读写与外部同步，并先保留本机还原点。已完成的任务保留原状态。结果不确定的任务需要确认后再处理。换机后请重新设置 AI 服务、外部连接授权与本机配对。完整备份含私人笔记和记忆，请用可信的方式保存与传输。

导出读取当前扩展保存的批注和划线，以及本地引擎中的笔记、记忆和任务。完整备份的预览会列出各项数量。之前保存的 `.marginbackup` 文件仍可从同一入口恢复。

## 快速开始

### 1. 克隆项目

```bash
git clone https://github.com/getupyang/knowledge-base-extension.git
cd knowledge-base-extension
```

### 2. 运行安装脚本

macOS / WSL：

```bash
bash setup.sh
bash start.sh
```

Windows PowerShell：

```powershell
.\setup.ps1
.\start.ps1
```

Windows CMD：

```bat
setup.cmd
start.cmd
```

安装脚本会引导你选择 AI 服务：

| 方式 | 适合谁 |
| --- | --- |
| Claude Code | 已安装并登录 Claude Code 的用户 |
| Codex CLI | 已安装并登录 Codex CLI 的用户 |
| 千问 / Qwen API | 有阿里云百炼或 Qwen API Key 的用户 |
| OpenRouter API | 有 OpenRouter API Key 的用户 |

### 3. 加载 Chrome 插件

1. 打开 `chrome://extensions`
2. 开启「开发者模式」
3. 点击「加载已解压的扩展程序」
4. 选择本仓库根目录，也就是包含 `manifest.json` 的目录

看到 Margin 图标出现在 Chrome 工具栏，就可以打开网页开始划线评论。

---

## 每次启动

macOS / WSL：

```bash
bash start.sh
```

Windows PowerShell：

```powershell
.\start.ps1
```

Windows CMD：

```bat
start.cmd
```

看到下面输出说明本地服务已就绪：

```text
✓ 知识库服务器：http://localhost:8765
✓ Agent API：http://localhost:8766
✓ Worker：PID xxxxx
```

---

## 隐私说明

Margin 接触的是你的阅读、批注、追问和纠正，所以默认策略必须足够保守。

| 数据 | 默认位置 | 说明 |
| --- | --- | --- |
| 批注和 AI 回复 | `~/.knowledge-base-extension/comments.db` | 本机 SQLite |
| 本地备份 | `~/.knowledge-base-extension/backups/` | 用于恢复，不是云端同步 |
| 项目背景 | `~/.knowledge-base-extension/project_context.md` | 你自己填写，可为空 |
| 用户偏好 | `~/.knowledge-base-extension/user_profile.md` | 本地私有文件 |
| 密钥配置 | `~/.kb_config` | 本机配置文件，不进 Git |
| Notion | 可选 | 只在你主动配置后使用 |

Margin 不默认扫描你的全量浏览历史。它更信任你主动划线、评论、纠正这些高置信动作。只看过一个页面，不等于你认同它，也不等于它应该变成记忆。

---

## 最近更新

- **v1.0.2** — 修复划线工具栏跑到页顶、右键评论无法打开或因轻微滚动消失的问题。跨行划线时，工具栏贴近选区，底部空间不足时移到上方。划线后就地输入，发送后在 Chrome 侧栏查看评注。网页重绘移除 Margin 浮窗时，浮窗会在原位置恢复。见[侧栏交互与回归检查](READER.md)。
- **v0.3.12** — 支持微信读书 Web reader 页选区评论；正文是 canvas/custom selection 时，仍可把选中文本带入右侧评论面板。
- **Windows 支持** — 支持 PowerShell / CMD 启动脚本；WSL 用户继续在 WSL 内使用 bash 脚本，不混用终端环境。
- **本地优先笔记本** — 本地 SQLite 是主数据源；Notion 作为可选备份和旧数据导入来源。

---

## 技术架构

| 层级 | 说明 |
| --- | --- |
| Chrome 插件 | 划线检测、评论入口、右侧评论面板、popup |
| Content script | 注入网页，处理选区、锚点、评论 UI |
| Agent API | 本地后端，默认端口 `8766` |
| 知识库浏览器 | 本地阅读和记忆笔记本，默认端口 `8765` |
| Worker | 处理后台异步任务和记忆增长 |
| SQLite | 本地批注、回复、notebook 数据 |
| 可选 Notion | 外部备份和旧数据导入 |

---

## 常见问题

### 不配置 Notion 会丢数据吗？

不会。主数据默认保存在本机 `~/.knowledge-base-extension/comments.db`。Notion 只是可选外部副本。

### 没有 Claude Code / Codex 能用吗？

可以。安装时选择千问 / Qwen API 或 OpenRouter API 即可。

### 为什么 AI 没有回复？

先检查本地 Agent API：

```bash
curl http://localhost:8766/health
```

如果失败，重新运行启动脚本。日志在：

```text
~/.knowledge-base-extension/.logs/agent_api.log
```

Windows 日志在：

```text
$HOME\.knowledge-base-extension\.logs\agent_api.log
```

### 插件更新后不生效怎么办？

打开 `chrome://extensions`，点击 Margin 的刷新按钮，然后刷新已经打开的网页。

### AI 提到了不属于我的项目怎么办？

这通常是本机私有上下文或旧数据导入问题。检查这些文件：

```bash
cat ~/.knowledge-base-extension/project_context.md
cat ~/.knowledge-base-extension/user_profile.md
cat ~/.knowledge-base-extension/learned_rules.json
```

如果你是新用户、空数据库，Margin 不应该借用开发者或其他用户的默认记忆。

---

## 目录结构

```text
knowledge-base-extension/
├── manifest.json              # Chrome 插件入口
├── setup.sh / start.sh        # macOS / WSL 安装和启动
├── setup.ps1 / start.ps1      # Windows PowerShell 入口
├── setup.cmd / start.cmd      # Windows CMD 入口
├── src/
│   ├── content/               # 页面注入、划线、评论 UI
│   ├── background/            # 插件后台
│   ├── popup/                 # 插件弹窗
│   ├── sidepanel/             # 侧边栏
│   └── notebook/              # 记忆笔记本前端
├── backend/
│   ├── server.py              # 本地知识库浏览器，端口 8765
│   ├── agent_api.py           # 本地 Agent API，端口 8766
│   ├── worker.py              # 后台任务 worker
│   └── llm_client.py          # LLM provider 适配
└── scripts/
    ├── kb-health              # 本地健康检查
    └── kb-regression          # 回归检查
```

---

## 反馈与交流

- 官网：[https://get-margin.vercel.app](https://get-margin.vercel.app)
- 问题反馈：[GitHub Issues](https://github.com/getupyang/knowledge-base-extension/issues)

如果你在安装、Windows、隐私或本地数据保存上遇到问题，也可以扫码加我微信，备注 `Margin`。

<p align="center">
  <img src="assets/contact/wechat-qr.jpg" width="220" alt="微信二维码" />
</p>

### 2026-12-02 · Codex 思考强度

记录时间：2026-12-02。实现 commit：`6650667`，分支：`codex/margin-codex-effort`。

使用 Codex 时，打开 Margin 插件 → **思考强度 → 调整**，可选择低、中、高，默认中。
保存成功后，从下一次请求起生效；不会改变正在进行的请求或你的全局 Codex 设置。
高档可能增加推理消耗，但低档不保证每次请求的总 token 都更少。

该功能涉及 popup、`backend/agent_api.py` 和 `backend/llm_client.py`。
选择保存为 `MEMAI_CODEX_EFFORT`；API 和 worker 每次调用都显式传入该值。
旧引擎会提示更新；无效配置可重新选择有效档位恢复。自定义模型若不支持所选档位会返回错误，不会静默换档。
更新后需重启 API/worker、在 `chrome://extensions` 重新加载插件；之后调整档位无需重启。

验证时间：2026-12-02。`npm test` 离线回归通过（后端 43 passed / 1 skipped）；
`node scripts/test-codex-effort-popup.js` 验证默认、保存、失败保留、旧引擎与 Claude/API 隔离。
浏览器测试支持 `MARGIN_TEST_CHROME` 指定独立测试浏览器，配置 API 使用 mock，未调用真实模型。
CLI 参数由 mock subprocess 验证。适用当前 Codex CLI 配置协议；档位支持范围、UI 和进程启动方式可能随版本过时。

### 2026-12-05 · 显示网页高亮

记录时间：2026-12-05。版本：`v0.4.1`。实现 commit：`47c2758`，开发分支：`codex/margin-highlight-visibility`。

打开 Margin 弹窗，切换 **显示网页高亮**。默认开启，设置保存在当前 Chrome 配置中，并应用于已打开和之后打开的网页。关闭时仍可划线、写批注和打开网页右侧的评注。重新开启后，已有划线与隐藏期间保存的划线都会显示。

更新扩展后，在 Chrome 的扩展程序管理页重新加载 Margin，再刷新已打开的网页。正常切换时即时生效。此功能由 `src/popup/` 与 `src/content/index.js` 实现，适用于 Margin 注入的网页。以上弹窗位置与加载步骤对应 v0.4.1，可能随版本变化。

2026-12-05 通过 `npm test`、`node scripts/test-highlight-visibility.js` 与 `node scripts/test-codex-effort-popup.js` 验证。Chrome 回归使用合成网页和模拟服务。

## 2026-12-09 · macOS 换机与正式下载

备份和恢复的基础实现为 `codex/margin-backup-restore` 的 `e8747c0`，正式发布分支为 `codex/margin-backup-release`，交付版本为 `v0.4.2`。发布涉及安装器、Chrome 插件、笔记本、SQLite 迁移与本机 Chrome 旧记录补齐。验证入口为 `npm test`、`python3 scripts/build-store-zip` 和 `node scripts/test-backup-ui-browser.js`。新版完整备份含凭据以外的本地数据，请通过个人可信渠道传输。Chrome 配置位置、安装界面及 LevelDB 文件格式可能随浏览器版本变化。

运行订阅登录等开发分支的设备可以继续使用原版本。发布不会推送更新到正在运行的进程。正式引擎与默认开发安装共用本机端口，进行正式切换前请先结束实验。新机独立授权后可检查 AI 回复及 Growth 是否正常续接。

## 2026-12-10 · 从当前 Margin 直接导出

在「备份与恢复」点击「导出阅读记录」，或点击「查看备份内容」后下载完整备份。整个流程不需要读取 Chrome 的网页存储。此说明对应以 `main@2206ff1` 为基础的 `codex/direct-backup-export` 更新，涉及扩展备份页和本地备份接口。使用 `npm test` 和 `node scripts/test-mac-backup-browser.js` 验证导出与恢复。界面和存储范围可能随版本变化。
