#!/usr/bin/env node
/**
 * AI 回复完成提醒 E2E：点击“查看”时只展开对应卡片，省掉二次点击“展开全部”。
 */
const { chromium } = require("playwright");
const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function makeLongReply(label) {
  return Array.from(
    { length: 16 },
    (_, index) => `${label}第 ${index + 1} 段：这是一段足够长的 AI 回复，用来确保评论卡片超过默认折叠高度。`,
  ).join("\n\n");
}

function makeFixtureComments() {
  const createdAt = new Date().toISOString();
  return ["第一张", "第二张"].map((label, index) => ({
    id: 910001 + index,
    excerpt: `${label}卡片对应的网页划线`,
    text: `${label}卡片的用户评论`,
    createdAt,
    replies: [{
      id: 920001 + index,
      text: makeLongReply(label),
      isAI: true,
      createdAt,
    }],
  }));
}

function startFixtureServer() {
  const html = `<!doctype html>
    <html>
      <head><meta charset="utf-8"><title>AI ready auto expand fixture</title></head>
      <body><h1>测试页面</h1><p>用于验证 AI 回复完成提醒的目标卡片展开行为。</p></body>
    </html>`;
  const server = http.createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(html);
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve(server));
  });
}

function makeOfflineExtensionCopy(origin) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "margin-ai-ready-ext-"));
  fs.copyFileSync(path.join(ROOT, "manifest.json"), path.join(dir, "manifest.json"));
  fs.cpSync(path.join(ROOT, "src"), path.join(dir, "src"), { recursive: true });
  fs.cpSync(path.join(ROOT, "assets"), path.join(dir, "assets"), { recursive: true });

  const backgroundPath = path.join(dir, "src", "background", "index.js");
  const background = fs.readFileSync(backgroundPath, "utf8")
    .replaceAll("http://localhost:8766", "http://127.0.0.1:9");
  fs.writeFileSync(backgroundPath, background);

  const contentPath = path.join(dir, "src", "content", "index.js");
  const content = fs.readFileSync(contentPath, "utf8");
  const trustedLocalReader = '    "http://127.0.0.1:8765",';
  assert(content.includes(trustedLocalReader), "找不到测试桥受信任来源配置");
  fs.writeFileSync(
    contentPath,
    content.replace(trustedLocalReader, `${trustedLocalReader}\n    "${origin}",`),
  );
  return dir;
}

async function openFoldedPanel(page) {
  await page.waitForSelector("#kb-badge", { timeout: 8000 });
  await page.click("#kb-badge");
  await page.waitForSelector("#kb-comment-panel:not(.kb-btn-hidden)", { timeout: 3000 });
  await page.waitForFunction(() => (
    document.querySelectorAll(".kb-cmt-content.overflowing").length === 2
  ));
  const expandedIds = await page.locator(".kb-cmt-content.expanded").evaluateAll(
    elements => elements.map(element => element.id),
  );
  assert(expandedIds.length === 0, `普通打开面板时不应自动展开：${expandedIds.join(", ")}`);
}

async function markUnreadAndGetTarget(page) {
  await page.evaluate(() => {
    window.postMessage({ __kb_test: "simulate_unread_ai_reply" }, "*");
  });
  const unreadCard = page.locator(".kb-cmt-card.kb-ai-unread");
  await unreadCard.waitFor({ state: "visible", timeout: 3000 });
  const targetId = await unreadCard.getAttribute("id");
  assert(targetId, "没有找到未读 AI 回复对应卡片");
  return targetId.replace("kb-cmt-", "");
}

async function assertOnlyTargetExpanded(page, targetId, entryLabel) {
  const targetContent = page.locator(`#kb-cmt-content-${targetId}`);
  const targetButton = page.locator(`#kb-cmt-expand-${targetId}`);
  assert(await targetContent.evaluate(element => element.classList.contains("expanded")),
    `${entryLabel}后目标卡片仍是折叠状态`);
  assert((await targetButton.textContent()).trim() === "收起 ↑",
    `${entryLabel}后展开按钮没有同步为“收起 ↑”`);

  const expandedIds = await page.locator(".kb-cmt-content.expanded").evaluateAll(
    elements => elements.map(element => element.id),
  );
  assert(expandedIds.length === 1 && expandedIds[0] === `kb-cmt-content-${targetId}`,
    `${entryLabel}不应展开其他卡片：${expandedIds.join(", ")}`);
}

async function main() {
  const server = await startFixtureServer();
  const address = server.address();
  const origin = `http://127.0.0.1:${address.port}`;
  const extensionDir = makeOfflineExtensionCopy(origin);
  require("./inline-panel-fixture.cjs")(extensionDir);
  const profileDir = fs.mkdtempSync(path.join(os.tmpdir(), "margin-ai-ready-profile-"));
  let context;

  try {
    context = await chromium.launchPersistentContext(profileDir, {
      channel: "chromium", headless: process.env.MARGIN_TEST_HEADED !== "1",
      viewport: { width: 1200, height: 800 },
      args: [
        `--disable-extensions-except=${extensionDir}`,
        `--load-extension=${extensionDir}`,
      ],
    });
    const page = await context.newPage();
    await page.addInitScript((comments) => {
      const storageUrl = location.href.split("#")[0].split("?")[0].replace(/\/$/, "");
      localStorage.setItem(`kb_comments_${storageUrl}`, JSON.stringify(comments));
    }, makeFixtureComments());

    await page.goto(origin, { waitUntil: "domcontentloaded" });
    await openFoldedPanel(page);
    const noticeTargetId = await markUnreadAndGetTarget(page);
    await page.locator("#kb-cp-ai-notice [data-jump-unread-ai]").click();
    await assertOnlyTargetExpanded(page, noticeTargetId, "点击顶部回复完成提醒“查看”");
    console.log("✓ 顶部回复完成提醒只展开对应卡片");

    await page.reload({ waitUntil: "domcontentloaded" });
    await openFoldedPanel(page);
    const cardTargetId = await markUnreadAndGetTarget(page);
    await page.locator(`#kb-cmt-${cardTargetId} [data-jump-ai]`).click();
    await assertOnlyTargetExpanded(page, cardTargetId, "点击卡片内“AI 已回复 · 查看”");
    console.log("✓ 卡片内 AI 已回复入口只展开对应卡片");
  } finally {
    if (context) await context.close();
    await new Promise(resolve => server.close(resolve));
    fs.rmSync(extensionDir, { recursive: true, force: true });
    fs.rmSync(profileDir, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(`✗ ${error.message}`);
  process.exit(1);
});
