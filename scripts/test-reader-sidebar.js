#!/usr/bin/env node
// Exercise Chrome's real tab-specific side panel, including viewport changes.
// A fixed Playwright viewport would mask the resize. Use an isolated packaged
// extension and a synthetic origin with the engine replaced before launch.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "..");

// Side panels are browser-owned targets and not listed in context.pages().
async function panelSession(cdp) {
  let target;
  await until(async () => {
    target = (await cdp.send("Target.getTargets")).targetInfos.find(t => t.url.includes("/sidepanel/reader.html?"));
    return target;
  }, "Chrome side panel");
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId: target.targetId, flatten: false });
  let id = 0;
  function send(method, params) {
    const seq = ++id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error("Timeout: " + method)), 4000);
      function onMessage(event) {
        if (event.sessionId !== sessionId) return;
        const data = JSON.parse(event.message);
        if (data.id !== seq) return;
        clearTimeout(timer);
        cdp.off("Target.receivedMessageFromTarget", onMessage);
        if (data.error) reject(Error(data.error.message));
        else resolve(data.result);
      }
      cdp.on("Target.receivedMessageFromTarget", onMessage);
      cdp.send("Target.sendMessageToTarget", {
        sessionId, message: JSON.stringify({id: seq, method, params}),
      }).catch(reject);
    });
  }
  async function read(expression) {
    const result = await send("Runtime.evaluate", {expression, returnByValue:true});
    if (result.exceptionDetails) throw Error(result.exceptionDetails.exception.description);
    return result.result.value;
  }
  async function click(selector) {
    // While Chrome animates the divider, hit-testing coordinates still move.
    let last;
    await until(async () => {
      const width = await read("innerWidth");
      const stable = width > 250 && last === width;
      last = width;
      return stable;
    }, "panel width stable");
    const point = await read(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      el.scrollIntoView({block:"center"});
      const r = el.getBoundingClientRect();
      return {x:r.left+r.width/2,y:r.top+r.height/2};
    })()`);
    for (const type of ["mousePressed", "mouseReleased"]) {
      await send("Input.dispatchMouseEvent", { type, ...point, button:"left", clickCount:1 });
    }
  }
  async function dragText(selector) {
    const { x, y, end } = await read(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      el.scrollIntoView({ block: "center" });
      const range = document.createRange();
      range.selectNodeContents(el);
      const rect = range.getClientRects()[0];
      return { x: rect.left, y: rect.top + rect.height / 2, end: rect.right };
    })()`);
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: end, y, button: "left", buttons: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: end, y, button: "left", clickCount: 1 });
    return read("getSelection().toString().trim()");
  }
  return { read, click, dragText, type: text => send("Input.insertText", {text}), wait: expr => until(() => read(expr), expr) };
}
async function until(predicate, label) {
  for (let i = 0; i < 160; i++) {
    if (await predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 60));
  }
  throw Error("Timeout: " + label);
}

async function main() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "margin-sidebar-"));
  const ext = path.join(dir, "extension");
  let context;
  try {
    execFileSync("python3", ["scripts/build-store-zip", "--out", dir], { cwd: root });
    execFileSync("unzip", ["-q", path.join(dir, "margin-v" + require("../manifest.json").version + ".zip"), "-d", ext]);
    const bg = path.join(ext, "src/background/index.js");
    fs.writeFileSync(bg, fs.readFileSync(bg, "utf8").replaceAll("http://localhost:8766", "http://127.0.0.1:9")
      .replace("async function apiProxy(path, options = {}) {", `
        globalThis.calls = [];
        async function apiProxy(path, options = {}) {
          calls.push({path, body: JSON.parse(options.body || "null")});
          const result = path.startsWith("/comments?") ? [] : { id: 201, replies: [], success: true };
          if (path === "/comments/201" && calls.some(c => c.path.endsWith("/rerun"))) {
            result.replies = [{author:"agent", id:202, content:"**A boat** <button data-ask-ai='1'>test</button>"}];
          }
          return { ok: true, status: 200, bodyText: JSON.stringify(result) };
        }
        async function unusedProxy(path, options = {}) {`));
    const installed = process.env.MARGIN_TEST_CHROME === "1";
    context = await chromium.launchPersistentContext(path.join(dir, "profile"), {
      channel: installed ? "chrome" : "chromium", headless: true, viewport: null,
      ignoreDefaultArgs: ["--disable-extensions"],
      args: ["--window-size=1440,900", "--enable-unsafe-extension-debugging"],
    });
    const browser = await context.browser().newBrowserCDPSession();
    await browser.send("Extensions.loadUnpacked", { path: ext });
    console.log("Testing browser", context.browser().version());
    context.setDefaultTimeout(6000);
    const worker = context.serviceWorkers()[0] || await context.waitForEvent("serviceworker");
    await worker.evaluate(() => chrome.storage.local.set({ margin_auto_ai_reply: false }));
    const closeNativePanel = () => worker.evaluate(async () => {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      await chrome.sidePanel.close({ tabId: tab.id });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    await context.route("https://reader.test/**", r => r.fulfill({ contentType: "text/html", body: `
      <!doctype html><style>body{margin:0;width:100vw}footer{position:fixed;right:0;bottom:0}
      @media(max-width:1200px){main{display:grid}}</style>
      <body style="margin-right: 7px"><main><p>Blue water and a small boat.</p></main><footer>Send</footer>` }));
    await page.goto("https://reader.test/story");
    const cdp = await context.newCDPSession(page);
    // A focused element inside a background document cannot receive keys.
    // Playwright normally emulates focus even for background documents.
    await cdp.send("Emulation.setFocusEmulationEnabled", { enabled: false });
    await page.waitForSelector("#kb-badge");
    const width = await page.evaluate(() => innerWidth);
    const sourceFocused = () => page.evaluate(() => document.hasFocus() && document.activeElement.id === "kb-quick-note");
    await page.locator("p").click({ clickCount: 3 });
    await page.click("#kb-bar-comment");
    await page.keyboard.type("A quiet crossing");
    assert(await sourceFocused());
    assert.equal(await page.evaluate(() => innerWidth), width);
    assert.equal(await page.getAttribute("#kb-badge", "aria-expanded"), "false");
    assert(await page.evaluate(() => {
      const box = document.querySelector("#kb-quick-note").getBoundingClientRect();
      const mark = document.querySelector("mark.kb-comment-highlight").getBoundingClientRect();
      return box.top >= mark.bottom && box.top - mark.bottom <= 14 && box.right <= innerWidth;
    }));
    await page.evaluate(() => {
      const host = document.querySelector("#kb-quick-note");
      host.click();
      host.dispatchEvent(new KeyboardEvent("keydown", { ctrlKey:true, key:"Enter" }));
    });
    assert.equal(await worker.evaluate(() => calls.some(c => c.path === "/comments")), false);
    await page.keyboard.press("Control+Enter");
    console.log("✓ closed panel: type first character immediately at mark, submit before resize");
    await page.waitForFunction(w => innerWidth < w - 350, width);
    await page.waitForFunction(() => getComputedStyle(document.querySelector("main")).display === "grid");
    assert.equal(await page.locator("#kb-comment-panel:not(.kb-btn-hidden)").count(), 0);
    assert.equal(await page.evaluate(() => document.body.style.marginRight), "7px");
    assert(await page.evaluate(() => document.querySelector("footer").getBoundingClientRect().right === innerWidth));
    console.log("✓ native viewport", width, "→", await page.evaluate(() => innerWidth));
    let panel = await panelSession(cdp);
    await panel.wait('document.querySelector(".kb-cmt-text")?.textContent === "A quiet crossing"');
    await until(() => worker.evaluate(() => calls.some(c => c.path === "/comments" &&
      c.body.selected_text.includes("Blue water") && c.body.comment === "A quiet crossing")), "saved with quote");
    assert(await panel.read('!document.querySelector("#kb-cp-header, #kb-cp-close, #kb-panel-resizer, #kb-cp-footer")'));
    assert(await panel.read('document.querySelector("#kb-cp-summary #kb-cp-count").textContent === "1 条评注"'));
    assert(await panel.read('document.querySelector("#kb-cp-new-btn").getBoundingClientRect().bottom <= document.querySelector("#kb-cp-body").getBoundingClientRect().top'));
    await panel.wait('document.querySelector("#kb-toast")?.textContent.includes("已保存")');
    assert.equal(await page.locator("#kb-toast").count(), 0);
    await panel.click("#kb-cp-new-btn");
    await panel.wait('document.activeElement.id === "kb-cp-textarea"');
    await panel.type("Untrusted");
    await panel.read('document.querySelector("#kb-cp-send-btn").click()');
    assert.equal(await worker.evaluate(() => calls.filter(c => c.path === "/comments").length), 1);
    assert(await panel.read(`(() => {
      const t = document.querySelector("#kb-toast").getBoundingClientRect();
      const editor = document.querySelector("#kb-cp-input-area").getBoundingClientRect();
      return t.bottom < editor.top && t.left > 0 && t.right < innerWidth &&
        Math.abs(t.left + t.right - innerWidth) < 2;
    })()`));
    assert(await panel.read('document.querySelector("#kb-cp-count").offsetHeight > 0'));
    console.log("✓ count above notes, save toast inside panel and above editor");
    await panel.click(".kb-cmt-quote");
    await page.waitForSelector("mark.kb-mark-pulse");
    await closeNativePanel();
    await page.waitForFunction(w => innerWidth === w, width);
    await page.waitForSelector('#kb-badge[aria-expanded="false"]');
    console.log("✓ trusted submit, quote → source, close and width restored");
    await page.reload();
    await page.click("mark.kb-comment-highlight");
    panel = await panelSession(cdp);
    await panel.wait('document.querySelector(".kb-cmt-card.kb-flash")?.textContent.includes("A quiet crossing")');
    await panel.click("[data-ask-ai]");
    await panel.wait('document.body.innerText.includes("AI 思考中")');
    await page.waitForFunction(() => Object.values(localStorage).some(v => v.includes("aiPending")));
    await panel.wait('document.querySelector(".kb-reply-body strong")?.innerText === "A boat"');
    assert.equal(await panel.read('document.querySelector(".kb-reply-body button") === null'), true);
    assert.equal(await panel.dragText(".kb-cmt-text"), "A quiet crossing");
    assert.equal(await panel.dragText(".kb-reply-body strong"), "A boat");
    assert.equal(await page.locator("mark.kb-mark-pulse, #kb-sel-bar").count(), 0);
    console.log("✓ selecting notes and AI answers does not jump to the source");
    await panel.click("[data-open-reply]");
    await panel.wait('document.activeElement.id.startsWith("kb-reply-ta-")');
    await panel.type("Where is it going?");
    // Update the card while the editor has a selection. A physical click on
    // feedback would itself move focus, masking a re-render regression.
    await panel.read(`document.activeElement.setSelectionRange(6, 8);
      document.querySelector("[data-ai-feedback-up]").click()`);
    await panel.wait('document.querySelector("[data-ai-feedback-up].active")');
    assert.deepEqual(await panel.read(`[document.activeElement.value, document.activeElement.selectionStart,
      document.activeElement.selectionEnd]`), ["Where is it going?", 6, 8]);
    console.log("✓ reply text, focus and selection survive feedback refresh");
    await panel.click("[data-send-reply]");
    await until(() => worker.evaluate(() => calls.some(c => c.path === "/comments/201/reply" &&
      c.body.content === "Where is it going?")), "follow-up saved");
    await page.click("#kb-badge");
    await page.waitForFunction(w => innerWidth === w, width);
    await page.waitForSelector('#kb-badge[aria-expanded="false"]');
    console.log("✓ reload, source → card, AI pending, Markdown, follow-up and badge close");
    await page.click("#kb-badge");
    panel = await panelSession(cdp);
    await panel.wait('document.querySelector("#kb-cp-new-btn")?.offsetWidth');
    await panel.click("#kb-cp-new-btn");
    await panel.wait('document.activeElement.id === "kb-cp-textarea"');
    await panel.type("In progress");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "In progress"');
    console.log("✓ new note draft");
    const other = await context.newPage();
    await other.goto("https://reader.test/other");
    await other.waitForSelector("#kb-badge");
    assert.equal(await other.evaluate(() => innerWidth), width);
    console.log("✓ other tab isolated");
    await page.bringToFront();
    await page.waitForFunction(w => innerWidth < w - 200, width);
    await panel.wait('document.querySelector("#kb-cp-textarea")?.value === "In progress"');
    await closeNativePanel();
    await page.waitForSelector('#kb-badge[aria-expanded="false"]');
    await page.waitForFunction(w => innerWidth === w, width);
    await page.click("#kb-badge");
    panel = await panelSession(cdp);
    await panel.wait('document.querySelector("#kb-cp-textarea")?.value === "In progress"');
    console.log("✓ draft restore");
    await page.evaluate(() => history.pushState({}, "", "/new"));
    await panel.wait('document.querySelector(".kb-empty") && !document.querySelector("#kb-cp-textarea").value');
    await panel.wait('document.querySelector("#kb-cp-summary #kb-cp-new-btn")?.offsetWidth');
    assert.equal(await panel.read('document.querySelector("#kb-cp-count").textContent'), "0 条评注");
    console.log("✓ separate tabs, browser close, draft restore and SPA navigation");
    await page.bringToFront();
    await page.locator("p").click({ clickCount: 3 });
    await page.click("#kb-bar-comment");
    await page.keyboard.type("Second draft");
    assert(await sourceFocused());
    await page.click("footer");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "Second draft"');
    assert.equal(await page.locator("#kb-quick-note").count(), 0);
    assert.equal(await page.evaluate(() => document.hasFocus()), true);
    console.log("✓ repeat selection, type without clicking, move same draft to panel on blur");
    await page.evaluate(() => document.querySelector("main").insertAdjacentHTML("beforeend", "<div id='b'>Two red balloons.</div>"));
    await page.locator("#b").click({ clickCount: 3 });
    await page.click("#kb-bar-comment");
    await page.keyboard.type("Independent");
    await panel.wait('document.querySelector("#kb-cp-input-area").offsetHeight === 0');
    await page.click("footer");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "Independent"');
    await page.locator("p mark").click();
    await page.click("footer");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "Second draft"');
    await page.locator("#b mark").click();
    await page.click("footer");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "Independent"');
    await page.locator("#b mark").click();
    await page.keyboard.press("Escape");
    await page.waitForSelector("#b mark", {state:"detached"});
    await page.locator("p mark").click();
    assert(await sourceFocused());
    await page.click("footer");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "Second draft"');
    console.log("✓ original draft survives editing and cancelling a different quote");
    await page.locator("p mark").click();
    await page.keyboard.type("!");
    await page.click("footer");
    await panel.wait('document.querySelector("#kb-cp-textarea").value === "Second draft!"');
    console.log("✓ selecting the same mark again resumes the existing draft");
    await page.locator("p mark").click();
    await until(sourceFocused, "keyboard focus before Escape");
    await page.keyboard.press("Escape");
    await page.waitForSelector("mark.kb-comment-highlight", { state: "detached" });
    assert.equal(await page.locator("#kb-quick-note").count(), 0);
    await page.locator("p").click({ clickCount: 3 });
    await page.click("#kb-bar-comment");
    await until(sourceFocused, "keyboard focus before close");
    await page.waitForSelector("mark.kb-comment-highlight");
    await closeNativePanel();
    await page.waitForFunction(w => innerWidth === w, width);
    await page.waitForSelector('#kb-badge[aria-expanded="false"]');
    assert.equal(await page.locator("#kb-quick-note").count(), 0);
    assert.equal(await page.locator("mark.kb-comment-highlight").count(), 0);
    assert.equal(await page.evaluate(() => document.body.style.marginRight), "7px");
    console.log("✓ closing an empty composer removes only the temporary highlight");

    await worker.evaluate(() => chrome.storage.local.set({margin_auto_ai_reply:true}));
    await page.locator("p").click({ clickCount:3 });
    await page.click("#kb-bar-comment");
    await page.keyboard.insertText("第一句中文");
    assert(await sourceFocused());
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await until(() => worker.evaluate(() => calls.some(c => c.path === "/comments" &&
      c.body.comment === "第一句中文" && c.body.selected_text.includes("Blue water"))), "send button after Chinese input");
    await page.waitForFunction(w => innerWidth < w - 200, width);
    console.log("✓ Chinese text and keyboard activation of the short send button");

  } finally {
    await context?.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
