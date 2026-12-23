const { chromium } = require("playwright");
const http = require("http");
const os = require("os");
const path = require("path");
const fs = require("fs");

const EXTENSION_PATH = path.resolve(__dirname, "..");

// Synthetic bilingual passages cover inline links, emphasis and whitespace across nodes.
const passages = [
  [219, 'The library keeps a seasonal register ', '<a href="#">(updated by volunteers)</a>',
    ' and a permanent catalogue. Each entry records the shelf, the date of arrival and the edition. Readers can compare the two lists to find books that moved during the winter renovation. '.repeat(3).trimEnd()],
  [216, '为什么春天的借阅记录更少？'],
  [217, '<strong>A*B</strong>', ' 是这座图书馆用于区分版本的标记。'],
  [220, '馆员每月整理两份记录 ', '<em>（借阅和归还）</em>',
    '。遇到同名图书时，先核对版本，再核对架位。每次调架都保留原始编号，方便读者查找。'.repeat(5)],
];
const comments = passages.map(([id, ...parts]) => ({
  id, excerpt: parts.join("").replace(/<[^>]+>/g, ""), text: "示例批注 " + id,
}));

function html() {
  const paragraphs = passages.map(([, ...parts]) => "<p>" + parts.join("\n") + "</p>");
  return `<!doctype html><meta charset="utf-8"><title>anchor overlap regression</title>
    <main style="padding: 150vh 0"><article>${paragraphs.join("")}</article></main>`;
}

function excerptId(excerpt) {
  let h = 0;
  const s = (excerpt || "").trim();
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
  return "ex" + (h >>> 0).toString(36);
}

function normalize(value) {
  return String(value || "").replace(/\s+/g, " ").trim();
}

function compact(value) {
  return String(value || "").replace(/\s+/g, "").trim();
}

async function serve() {
  const server = http.createServer((req, res) => {
    res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    res.end(html());
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  return server;
}

async function run() {
  const server = await serve();
  const port = server.address().port;
  const url = `http://127.0.0.1:${port}/article`;
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "kb-anchor-overlap-"));
  const extension = path.join(profile, "offline-extension");
  fs.mkdirSync(extension);
  for (const name of ["manifest.json", "src", "assets"]) {
    fs.cpSync(path.join(EXTENSION_PATH, name), path.join(extension, name), { recursive: true });
  }
  require("./inline-panel-fixture.cjs")(extension);
  const bg = path.join(extension, "src/background/index.js");
  fs.writeFileSync(bg, fs.readFileSync(bg, "utf8").replaceAll("http://localhost:8766", "http://127.0.0.1:9"));
  const storageKey = `kb_comments_${url}`;
  const storedComments = comments.map(c => ({
    ...c,
    createdAt: new Date().toISOString(),
    replies: [],
  }));

  const context = await chromium.launchPersistentContext(profile, {
    channel: "chromium", headless: process.env.MARGIN_TEST_HEADED !== "1",
    args: [
      `--disable-extensions-except=${extension}`,
      `--load-extension=${extension}`,
    ],
    viewport: { width: 1280, height: 900 },
  });

  try {
    await context.addInitScript(({ key, value }) => {
      localStorage.setItem(key, JSON.stringify(value));
    }, { key: storageKey, value: storedComments });

    const page = await context.newPage();
    page.on("console", msg => console.log(`[page:${msg.type()}] ${msg.text()}`));
    page.on("pageerror", err => console.log(`[pageerror] ${err.message}`));
    await page.goto(url, { waitUntil: "domcontentloaded" });
    await page.click("#kb-badge");
    await page.waitForSelector("#kb-cmt-219", { state: "attached", timeout: 10000 });
    await page.waitForFunction(() => document.querySelectorAll("mark.kb-comment-highlight").length >= 4, null, { timeout: 10000 });

    for (const c of comments) {
      const id = excerptId(c.excerpt);
      const markTexts = await page.$$eval(`mark.kb-comment-highlight[data-excerpt-id="${id}"]`, nodes =>
        nodes.map(n => n.textContent || "")
      );
      if (!markTexts.length) {
        const debug = await page.evaluate(expected => ({
          bodyTextHasExcerpt: document.body.textContent.includes(expected),
          bodyTextHasNormalizedExcerpt: document.body.textContent.replace(/\s+/g, " ").trim().includes(expected.replace(/\s+/g, " ").trim()),
          markCount: document.querySelectorAll("mark.kb-comment-highlight").length,
          bodyStart: document.body.innerHTML.slice(0, 1500),
        }), c.excerpt);
        console.log("missing mark debug:", JSON.stringify(debug, null, 2));
        throw new Error(`missing mark for comment ${c.id}`);
      }
      const joined = normalize(markTexts.join(""));
      const expected = normalize(c.excerpt);
      if (joined !== expected && compact(joined) !== compact(expected)) {
        throw new Error(`mark text mismatch for comment ${c.id}: ${joined.slice(0, 120)}`);
      }
    }

    for (const c of comments) {
      // The extension runs in an isolated world. A page prototype spy cannot
      // observe its scrollIntoView calls. Check the visible result instead.
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
      await page.evaluate(id => {
        document.querySelector(`#kb-cmt-${id}`).dispatchEvent(new MouseEvent("click", { bubbles: true }));
      }, c.id);
      const markId = excerptId(c.excerpt);
      await page.waitForFunction(id => {
        return Array.from(document.querySelectorAll(`mark.kb-comment-highlight[data-excerpt-id="${id}"]`))
          .some(mark => mark.classList.contains("kb-mark-pulse"));
      }, markId, { timeout: 3000 });
      await page.waitForFunction(id => {
        const mark = document.querySelector(`mark.kb-comment-highlight[data-excerpt-id="${id}"]`);
        const rect = mark.getBoundingClientRect();
        return window.scrollY > 0 && rect.bottom > 0 && rect.top < window.innerHeight;
      }, markId, { timeout: 3000 });
    }

    console.log("PASS anchor overlap regression: all 4 synthetic excerpts create marks and card clicks scroll");
  } finally {
    await context.close();
    server.close();
    fs.rmSync(profile, { recursive: true, force: true });
  }
}

run().catch(err => {
  console.error(err);
  process.exit(1);
});
