# Margin 隐私政策 / Privacy Policy

最后更新 / Last updated: 2026-12-20

## 一句话

你的划线、批注、网页内容默认保存在你自己的电脑上。发送新批注时，Margin 默认会将批注和相关上下文发送给你选择的 AI 服务以获取回复。你可以在插件弹窗关闭「发送批注后自动请 AI 回复」，再按需手动请求回复。Margin 不会将阅读正文或批注用于广告。请避免在不信任的网页上记录敏感信息。网页自身的脚本也能读取保存在该站点 localStorage 的批注和回复。

## 数据地图：每类数据从哪来、存在哪、给谁、怎么删

| 数据 | 怎么产生 | 存在哪 | 会发给谁 | 怎么删除 |
|---|---|---|---|---|
| 划线、批注、与 AI 的对话 | 你在网页上主动划线/写批注 | 你电脑上的浏览器存储 + 你本机的 Margin 引擎（`~/.knowledge-base-extension`） | 你的 AI 调用由你本机引擎直连你自己的 AI 服务（ChatGPT 订阅 / Claude Code / Codex / 你自己的 API Key） | 删除本机数据目录；卸载插件清除浏览器存储 |
| Notion 备份（可选） | 你在插件里主动开启并提供自己的 Notion 授权 | 你自己的 Notion 数据库 | 只发给**你自己的** Notion 账户 | 在插件里关闭开关；在你的 Notion 里删除 |
| ChatGPT 订阅授权（可选） | 官方登录并授权 | 本机加密文件和系统钥匙串，扩展仅显示账号与状态 | OpenAI 接收认证请求及你主动调用时相关的网页、对话和记忆上下文，可能使用搜索 | 在扩展退出并在 ChatGPT 撤销授权。保留的账号映射可按[说明](CHATGPT.md)清理 |
| 配对令牌 | 插件与你本机引擎首次连接时自动生成 | 你电脑本地（浏览器存储 + `~/.kb_config`，权限 600） | 只在你电脑内部使用（浏览器 ↔ 本机引擎） | 删除 `~/.kb_config` 中对应行 |
| 双语阅读 | 你在页面开启翻译 | 浏览器页面 | 本地翻译由 Chrome 处理，首次可能下载模型。选择 GPT 订阅翻译时，将可见的待译段落发给 OpenAI | 关闭翻译或关闭页面 |
| 阅读记录 | 打开本机 localhost:8765/topics/ 或 getupyang.github.io/ai-builder-daily/reports/ 下的阅读页时自动记录，其他网页首次批注时也可能缓存正文 | 本机引擎记录网址、标题、最多 5 万字符的正文，作为后续阅读上下文 | 相关片段可能随 AI 请求发送给所选服务 | 清除本机数据目录 |
| 使用统计（可选） | 新装默认关闭，升级沿用原设置。开启后记录功能事件、随机安装和会话标识、网址哈希标识、模型、用量、耗时、错误类别等 | 本机记录，经引擎同步 | Margin 统计服务。统计不含网页正文、原始网址、划线或对话文本 | 在插件关闭「分享使用统计」，引擎收到变更后停止同步。已发送数据可通过下方联系方式申请清除 |
| 问题报告（可选） | 你主动点击"报告问题"并确认 | 先存本机 | 默认只含技术诊断信息（版本、耗时、错误码）。**任何正文内容都需要你逐项勾选并再次确认**才会附带 | 不提交即不产生 |

开启统计后首次同步时，本机引擎会向统计服务领取仅用于当前安装上报的短期凭据。统计服务为该安装分配匿名标识。用于续领的随机密钥保存在本机数据目录，常规 Margin 备份不包含这枚密钥。

卸载扩展不会清除网站的本地存储、本机引擎数据或已导出的备份。彻底删除时还需清除相关站点数据和本地副本。清除站点数据也会影响该网站的登录状态和其他设置。

## 我们不做的事

- 不读取 Chrome 浏览历史数据库。访问网页时，扩展可读取当前页面以恢复划线和批注。
- 不在使用统计中发送正文。提交问题报告时请核对主动附带的内容。
- 不出售用户数据。上述 AI、Notion 和诊断服务按相应功能处理数据。
- 不使用任何广告或跟踪 SDK

## 开源

Margin 的全部代码开源可查：https://github.com/getupyang/knowledge-base-extension
上述承诺可以在代码中逐条验证（埋点白名单：`backend/agent_api.py` 的 `_TELEMETRY_ALLOWED_KEYS`）。

## 联系

问题或数据请求：https://github.com/getupyang/knowledge-base-extension/issues

---

## English Summary

Margin stores your highlights, annotations, and AI conversations locally by default. Sending a new comment requests an AI reply by default, sharing the comment and relevant context with your provider. You can turn off automatic replies in the popup. AI calls go directly from your local engine to your own AI provider. ChatGPT plan requests can include page text, conversation history and relevant local memories. The local engine encrypts OAuth credentials using a key held in the OS vault. Sign out in Margin and manage access in ChatGPT settings. Optional Notion backup goes only to your own Notion account. Site scripts can access annotations and replies saved in that site's localStorage. Uninstalling the extension does not clear site data, local engine files or exported backups. The engine can cache the title, URL and text of annotated pages and automatically record readings on localhost:8765/topics/ and getupyang.github.io/ai-builder-daily/reports/. Relevant excerpts may be used in AI requests. Translation runs locally in supported Chrome versions or sends visible passages to OpenAI when GPT translation is selected. Optional usage reporting is off for new installs. Existing settings carry over. Reports include pseudonymous IDs, URL hashes, feature events, model usage and diagnostics, excluding raw URLs, page text and conversations. Turn off sharing in the popup to stop synchronization once the engine receives the setting. Contact us through GitHub Issues for deletion requests without posting personal content publicly. No ads or sale of user data.
