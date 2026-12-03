# 页面地址与旧批注兼容

记录时间：2026-12-02。适用：content script `0.4.0-page-identity-v2`。
修复 commit：`aed58eb`；开发分支：`codex/margin-page-identity`。
涉及文件：`src/content/index.js`、`scripts/test-page-identity*.js`、`scripts/browser-dom-harness.cjs`、`scripts/kb-regression`、`package.json`。
验证日期：2026-12-02；专项 13 项、离线回归与隔离 DOM 回归通过。

Margin 将新批注和高亮写入独立的 `kb_comments_v2:` / `kb_highlights_v2:` 本地桶。
微信 `/s?…` 长链接以 `__biz`、`mid`、`idx` 识别文章；分享参数变化不再分裂本地批注，不同文章也不再共用 `/s` 桶。身份字段缺失或重复时保留完整地址，不猜测归属。其他站点保留查询参数、fragment 和尾斜杠；短链与长链没有可靠映射时不自动合并。

## 旧数据不会被自动清理

- 原来的本地桶继续读取，不删除、不覆盖、不强行归属，也不清空 SQLite 或扩展备份。
- 旧桶中的批注可能仍出现在多篇文章，这是优先保留可见性的兼容策略。
- 新增记录保存自己的来源 URL、标题和页面身份；离线补传使用该来源。
- 无来源的旧批注仍可阅读，但不再按当前页面自动补传到后端。不能通过打开另一篇文章推断来源。
- 合并后端回复和旧桶回复时，保留本地尚未同步的回复。
- 后端仍保存原始来源 URL，按原 API 精确查询；本修复没有数据库迁移。跨链接恢复首先依赖本机新存储桶，未实现任意短链/长链互认。

更新后需在 `chrome://extensions` 重新加载 Margin，并刷新已打开的文章。仅更新文件不会替换已注入的旧脚本。控制台加载标识应为 `0.4.0-page-identity-v2`。

验收：在两篇文章分别新增批注；相互不应显示对方的新批注。重新打开原文或更换微信分享参数后，新旧批注、回复和高亮应仍在。旧数据误显示不作为删除依据。

## 验证

```sh
npm run test:page-identity
npm run test:page-identity-browser
npm test
```

浏览器测试使用合成页面和独立资料目录，后端离线，不调用真实模型。若没有 Playwright 专用浏览器，可使用已安装 Chrome 验证 DOM 行为：

```sh
MARGIN_TEST_CHROME=/path/to/chrome node --require ./scripts/browser-dom-harness.cjs scripts/test-page-identity-browser.js
```

此备用模式执行真实 content script，但 mock 扩展消息/存储接口，不等同于完整扩展加载验收。同一 harness 可运行 `test-comment-text-selection.js` 和 `test-ai-ready-auto-expand.js`。

回滚代码前应导出/备份新旧存储。旧版本不认识 v2 桶，因此降级后新批注可能暂时不可见；不要删除 v2 桶，也不要直接拿旧备份覆盖当前数据库。浏览器与身份规则可能随版本变化，这份说明以记录日期的实现为准。
