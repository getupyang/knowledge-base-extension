#!/usr/bin/env node
/**
 * 评论区拖选复制 E2E：用带全局 user-select:none 的宿主页加载真实扩展，
 * 验证自己的评论、自己的追问和 AI 回复都能由鼠标拖选并复制。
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

function makeFixtureComments() {
  const createdAt = new Date().toISOString();
  return [{
    id: 900001,
    excerpt: "宿主网页中的测试句子",
    text: "这是我自己的评论，应该支持拖选复制。",
    createdAt,
    replies: [
      { id: 900002, text: "这是我继续追问的内容，也应该支持复制。", isAI: false, createdAt },
      { id: 900003, text: "AI 回复正文应该支持复制。\n\n第二段同样可以复制。", isAI: true, createdAt },
    ],
  }];
}

function startFixtureServer() {
  const html = `<!doctype html>
    <html>
      <head>
        <meta charset="utf-8">
        <style>
          body, body * {
            -webkit-user-select: none !important;
            user-select: none !important;
          }
          body { margin: 40px; font: 16px sans-serif; }
        </style>
      </head>
      <body>
        <h1>宿主页面</h1>
        <p>宿主网页中的测试句子，用来模拟微信文章禁止文本选择的样式。</p>
      </body>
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

function makeOfflineExtensionCopy() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "margin-selection-ext-"));
  fs.copyFileSync(path.join(ROOT, "manifest.json"), path.join(dir, "manifest.json"));
  fs.cpSync(path.join(ROOT, "src"), path.join(dir, "src"), { recursive: true });
  fs.cpSync(path.join(ROOT, "assets"), path.join(dir, "assets"), { recursive: true });
  const backgroundPath = path.join(dir, "src", "background", "index.js");
  const background = fs.readFileSync(backgroundPath, "utf8")
    .replaceAll("http://localhost:8766", "http://127.0.0.1:9");
  fs.writeFileSync(backgroundPath, background);
  return dir;
}

async function dragSelectAndCopy(page, selector) {
  const locator = page.locator(selector);
  await locator.scrollIntoViewIfNeeded();
  const points = await locator.evaluate((root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let textNode = null;
    while (walker.nextNode()) {
      if ((walker.currentNode.nodeValue || "").trim().length >= 2) {
        textNode = walker.currentNode;
        break;
      }
    }
    if (!textNode) return null;
    const value = textNode.nodeValue || "";
    const first = value.search(/\S/);
    const last = Math.min(value.length - 1, first + 8);
    const charRect = (offset) => {
      const range = document.createRange();
      range.setStart(textNode, offset);
      range.setEnd(textNode, Math.min(offset + 1, value.length));
      const rect = range.getBoundingClientRect();
      return {
        left: rect.left,
        right: rect.right,
        y: rect.top + rect.height / 2,
      };
    };
    const start = charRect(first);
    const end = charRect(last);
    return {
      start: { x: start.left + 2, y: start.y },
      end: { x: end.right - 2, y: end.y },
    };
  });
  assert(points, `${selector} 没有可拖选的文本节点`);

  await page.evaluate(() => window.getSelection().removeAllRanges());
  await page.mouse.move(points.start.x, points.start.y);
  await page.mouse.down();
  await page.mouse.move(points.end.x, points.end.y, { steps: 12 });
  await page.mouse.up();

  const selected = await page.evaluate(() => window.getSelection().toString().trim());
  assert(selected, `${selector} 鼠标拖选后没有产生选区`);
  await page.keyboard.press(process.platform === "darwin" ? "Meta+C" : "Control+C");
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  assert(copied.trim(), `${selector} 复制后剪贴板为空`);
  assert(selected.includes(copied.trim()) || copied.includes(selected), `${selector} 复制内容与选区不一致`);
  return copied.trim();
}

async function main() {
  const server = await startFixtureServer();
  const address = server.address();
  const origin = `http://127.0.0.1:${address.port}`;
  const extensionDir = makeOfflineExtensionCopy();
  require("./inline-panel-fixture.cjs")(extensionDir);
  const profileDir = fs.mkdtempSync(path.join(os.tmpdir(), "margin-selection-profile-"));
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
    await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin });
    const page = await context.newPage();
    await page.addInitScript((comments) => {
      const storageUrl = location.href.split("#")[0].split("?")[0].replace(/\/$/, "");
      localStorage.setItem(`kb_comments_${storageUrl}`, JSON.stringify(comments));
    }, makeFixtureComments());
    await page.goto(origin, { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#kb-badge", { timeout: 8000 });
    await page.click("#kb-badge");
    await page.waitForSelector("#kb-comment-panel:not(.kb-btn-hidden)", { timeout: 3000 });
    await page.locator("#kb-comment-panel").evaluate(panel =>
      Promise.all(panel.getAnimations().map(animation => animation.finished.catch(() => {}))));

    const selectableStyles = await page.evaluate(() => ({
      comment: getComputedStyle(document.querySelector(".kb-cmt-text")).userSelect,
      userReply: getComputedStyle(document.querySelector(".kb-reply.user .kb-reply-body span")).userSelect,
      aiReply: getComputedStyle(document.querySelector(".kb-reply.ai .kb-reply-body p")).userSelect,
    }));
    assert(Object.values(selectableStyles).every(value => value === "text"),
      `正文仍继承宿主禁选样式：${JSON.stringify(selectableStyles)}`);

    const copiedComment = await dragSelectAndCopy(page, ".kb-cmt-text");
    const copiedUserReply = await dragSelectAndCopy(page, ".kb-reply.user .kb-reply-body");
    const copiedAiReply = await dragSelectAndCopy(page, ".kb-reply.ai .kb-reply-body p:first-child");

    console.log("✓ 宿主全局 user-select:none 下，三类正文 computed user-select 均为 text");
    console.log(`✓ 自己的评论可拖选复制：${copiedComment}`);
    console.log(`✓ 自己的追问可拖选复制：${copiedUserReply}`);
    console.log(`✓ AI 回复可拖选复制：${copiedAiReply}`);
  } finally {
    if (context) await context.close();
    await new Promise(resolve => server.close(resolve));
    fs.rmSync(extensionDir, { recursive: true, force: true });
    fs.rmSync(profileDir, { recursive: true, force: true });
  }
}

main().catch(error => {
  console.error(`✗ ${error.message}`);
  process.exit(1);
});
