#!/usr/bin/env node
// Real MV3 reader and synthetic local file. Exercise the in-page fallback with mocked engine transport.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

const article = `<!doctype html><meta charset="utf-8"><title>Library</title>
<article>
<nav><a href="#catalog">1. Winter catalog</a><a>Map notes</a></nav>
<table><tr><td>Index entry</td><td>Blue River</td></tr>
<tr><td>Other entry</td><td>Blue River</td></tr></table>
<p>${"filler ".repeat(85)}</p>
<h3 id="catalog">1. Winter catalog</h3>
<p id="body">Blue River begins here. <a>[A]</a></p>
<p id="twice">Blue River one. Blue River two.</p>
<p id="inline">A <em>rare</em> edition.</p>
<h3 id="legacy">Map notes</h3>
<p id="ambiguous">Unclear phrase or Unclear phrase</p>
</article>`;

async function main() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "margin-selection-"));
  const ext = path.join(dir, "extension");
  fs.mkdirSync(ext);
  for (const file of ["manifest.json", "src", "assets"]) {
    fs.cpSync(path.join(__dirname, "..", file), path.join(ext, file), { recursive: true });
  }
  require("./inline-panel-fixture.cjs")(ext);
  const bg = path.join(ext, "src/background/index.js");
  fs.writeFileSync(bg, fs.readFileSync(bg, "utf8").replaceAll("http://localhost:8766", "http://127.0.0.1:9")
    .replace("chrome.contextMenus.onClicked.addListener(", "globalThis.clickMenu = (")
    .replace("async function apiProxy(path, options = {}) {", `
      globalThis.calls = [];
      async function apiProxy(path, options = {}) {
        const body = JSON.parse(options.body || "null");
        calls.push({path, body});
        const result = path.startsWith("/comments?") ? [] : { id: calls.length + 2000, replies: [], success: true };
        return { ok: true, status: 200, bodyText: JSON.stringify(result) };
      }
      async function unusedProxy(path, options = {}) {`));
  const file = path.join(dir, "fixture.html");
  const url = pathToFileURL(file).href;
  fs.writeFileSync(file, article);
  const context = await chromium.launchPersistentContext(path.join(dir, "profile"), {
    channel: "chromium", headless: true, viewport: { width: 1380, height: 920 },
    args: ["--disable-extensions-except=" + ext, "--load-extension=" + ext],
  });
  try {
    const worker = context.serviceWorkers()[0] || await context.waitForEvent("serviceworker");
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.goto("chrome://extensions");
    await page.evaluate(id => chrome.developerPrivate.updateExtensionConfiguration({
      extensionId: id, fileAccess: true,
    }), new URL(worker.url()).hostname);
    await worker.evaluate(() => chrome.storage.local.set({ margin_auto_ai_reply: false }));
    await page.addInitScript(() => {
      if (localStorage.seeded) return;
      localStorage.seeded = "yes";
      const xpath = "/html/body/article[1]/h3[2]";
      const position = { startXPath: xpath, startOffset: 0, endXPath: xpath, endOffset: 9 };
      const note = { id: 100, agentCommentId: 100, excerpt: "Map notes", text: "Old note",
        sourceUrl: location.href, createdAt: "2026-01-01", replies: [] };
      localStorage.setItem("kb_highlights_" + location.href, JSON.stringify([{ ...note, position }]));
      localStorage.setItem("kb_comments_" + location.href, JSON.stringify([note,
        { ...note, id: 101, agentCommentId: 101, excerpt: "Unclear phrase" }]));
    });
    await page.goto(url);
    await page.waitForSelector("#legacy mark");
    assert.equal(await page.locator("#ambiguous mark, nav mark").count(), 0);

    // Docs layouts can scroll a positioned body while window.scrollY stays zero.
    await page.addStyleTag({ content: `
      html,body { height:100%; overflow:auto; margin:0 }
      body { position:relative }
      #scroll-test { padding:1000px 0 1000px 30%; width:260px; font:18px/1.5 sans-serif }
    ` });
    await page.evaluate(() => {
      const article = document.createElement("article");
      article.id = "scroll-test";
      article.innerHTML = "<p>A short line with <code>inline code</code> and a second line of text.</p>";
      document.body.prepend(article);
      article.querySelector("p").scrollIntoView({block:"center"});
    });
    const paragraph = page.locator("#scroll-test p");
    const bounds = await paragraph.evaluate(p => {
      const range = document.createRange();
      range.selectNodeContents(p);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      p.dispatchEvent(new MouseEvent("mouseup", {bubbles:true}));
      return { bottom:range.getBoundingClientRect().bottom, y:scrollY, bodyY:document.body.scrollTop };
    });
    assert.ok(bounds.bodyY > 500 && bounds.y === 0);
    const bar = await page.locator("#kb-sel-bar").boundingBox();
    assert.ok(Math.abs(bar.y - bounds.bottom - 8) < 1, "bar should sit below the last selected line");
    const selectionText = await paragraph.evaluate(p => {
      p.dispatchEvent(new MouseEvent("contextmenu", { bubbles:true }));
      const text = getSelection().toString();
      getSelection().removeAllRanges();
      return text;
    });
    await worker.evaluate(async excerpt => {
      const [tab] = await chrome.tabs.query({active:true, currentWindow:true});
      // The tab may omit its URL. A comment must still reach the selected frame.
      await clickMenu({menuItemId:"kb-comment", selectionText:excerpt, frameId:0}, {id:tab.id});
    }, selectionText);
    await page.waitForSelector("#kb-quick-note:focus-within");
    assert.equal(await page.locator("#kb-sel-bar").count(), 0);
    const before = await page.locator("#kb-quick-note").boundingBox();
    await page.evaluate(() => { document.body.scrollTop += 2; });
    await page.waitForFunction(y => {
      const box = document.querySelector("#kb-quick-note");
      return box && document.activeElement === box && Math.abs(box.getBoundingClientRect().top - y) < 1;
    }, before.y - 2);
    await page.keyboard.press("Escape");
    await page.waitForSelector("#kb-quick-note", {state:"detached"});
    assert.equal(await paragraph.locator("mark").count(), 0);

    const top = await paragraph.evaluate(p => {
      document.body.scrollTop += p.getBoundingClientRect().bottom - innerHeight + 6;
      const range = document.createRange();
      range.selectNodeContents(p);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      p.dispatchEvent(new MouseEvent("mouseup", {bubbles:true}));
      return range.getBoundingClientRect().top;
    });
    const flipped = await page.locator("#kb-sel-bar").boundingBox();
    assert.ok(Math.abs(top - flipped.y - flipped.height - 8) < 1, "near the bottom, show above the selection");
    await page.click("#kb-bar-comment");
    const note = await page.locator("#kb-quick-note").boundingBox();
    assert.ok(note.y >= 0 && note.y + note.height < top, "note should clear the entire multiline quote");
    await page.evaluate(() => { document.body.scrollTop = 0; });
    await page.waitForSelector("#kb-quick-note", {state:"detached"});
    console.log("PASS scrolled body, multiline toolbar, focused context-menu note, bottom edge and scroll away");
    await page.reload();
    await page.waitForSelector("#legacy mark");

    const select = async (selector, quote, last = false) => {
      await page.locator(selector).evaluate((el, { quote, last }) => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const start = last ? el.textContent.lastIndexOf(quote) : el.textContent.indexOf(quote);
        if (start < 0) throw Error("missing fixture quote");
        const range = document.createRange();
        let offset = 0;
        while (walker.nextNode()) {
          const node = walker.currentNode;
          if (start >= offset && start < offset + node.length) range.setStart(node, start - offset);
          if (start + quote.length <= offset + node.length) {
            range.setEnd(node, start + quote.length - offset);
            break;
          }
          offset += node.length;
        }
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
        el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
      }, { quote, last });
    };
    async function submit(selector, quote, text, last) {
      await select(selector, quote, last);
      await page.click("#kb-bar-comment");
      await page.keyboard.type(text);
      await page.keyboard.press("Control+Enter");
      await page.locator(".kb-cmt-text").filter({hasText:text}).first().waitFor({state:"attached"});
      await page.waitForSelector("#kb-cp-input-area.kb-input-collapsed", {state: "attached"});
    }
    await submit("#body", "Blue River", "first note");
    await submit("#twice", "Blue River", "second note", true);
    const requests = await worker.evaluate(() => calls.filter(c => c.path === "/comments").map(c => c.body));
    assert.equal(requests.length, 2);
    assert.equal(requests[0].surrounding_text.slice(200, 222), "Blue River begins here");
    assert.ok(requests[1].surrounding_text.slice(200).startsWith("Blue River two."));
    assert.ok(!requests[0].surrounding_text.includes("Index entry"));
    await select("#catalog", "Winter catalog");
    await page.click("#kb-bar-highlight");
    await select("#inline", "rare edition");
    await page.click("#kb-bar-highlight");
    await select("tr:first-child td:nth-child(2)", "Blue River");
    await page.click("#kb-bar-comment");
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("td mark").count(), 0);
    console.log("✓ separate contexts, cancelled selection, legacy parent path, ambiguous note");

    async function checkReload() {
      await page.reload();
      await page.waitForSelector("#twice mark");
      assert.equal(await page.locator("#body mark").innerText(), "Blue River");
      assert.equal(await page.locator("#twice mark").count(), 1);
      assert.equal(await page.locator("#twice mark").evaluate(el => el.nextSibling.data), " two.");
      assert.equal(await page.locator("#catalog mark").innerText(), "Winter catalog");
      assert.equal(await page.locator("#inline mark").evaluateAll(ms => ms.map(m => m.textContent).join("")), "rare edition");
      assert.equal(await page.locator("td mark,nav mark,#ambiguous mark").count(), 0);
    }
    await checkReload();
    await page.click("#kb-badge");
    await page.locator(".kb-cmt-card").filter({hasText: "first note"}).locator(".kb-cmt-quote").click();
    await page.waitForSelector("#body mark.kb-mark-pulse");
    assert.equal(await page.locator("#twice mark.kb-mark-pulse").count(), 0);
    await page.click('[data-ask-ai="100"]');
    await page.waitForFunction(() => Object.keys(localStorage)
      .filter(k => k.startsWith("kb_comments_v2:"))
      .some(k => JSON.parse(localStorage[k]).some(c => c.id === 100 && c.aiPending)));
    await worker.evaluate(async () => {
      for (let i = 0; i < 50 && !calls.some(c => c.path === "/comments/100/rerun"); i++) {
        await new Promise(resolve => setTimeout(resolve, 40));
      }
    });
    const rerun = await worker.evaluate(() => calls.find(c => c.path === "/comments/100/rerun"));
    assert.ok(rerun.body.surrounding_text.slice(200).startsWith("Map notes"));
    console.log("✓ reload, cross-node range, scoped card navigation and corrected legacy AI request");

    fs.writeFileSync(file, article.replace('<p id="body">', '<p>Inserted paragraph</p><p id="body">'));
    await checkReload();
    console.log("✓ shifted paths resolved using neighboring text");

    // Use the same paragraph twice. The later selection splits the text
    // node saved by the first one. Both must survive the next restore.
    await submit("#twice", "Blue River", "third note", false);
    await page.reload();
    await page.waitForSelector("#body mark");
    assert.equal(await page.locator("#twice mark").count(), 2);
    await page.click("#kb-badge");
    await page.locator(".kb-cmt-card").filter({hasText: "second note"}).locator(".kb-cmt-quote").click();
    await page.waitForSelector("#twice mark.kb-mark-pulse");
    assert.equal(await page.locator("#twice mark.kb-mark-pulse").evaluate(el => el.nextSibling.data), " two.");
    console.log("✓ separate repeated selections in the same paragraph");

    fs.writeFileSync(file, article.replace(/<p id="(body|twice)">.*?<\/p>/g, ""));
    await page.reload();
    await page.waitForSelector("#catalog mark");
    assert.equal(await page.locator("td mark,nav mark").count(), 0);
    assert.deepEqual(errors, []);
    console.log("✓ removed passages do not jump back to index entries");
  } finally {
    await context.close();
    fs.rmSync(dir, {recursive: true, force: true});
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
