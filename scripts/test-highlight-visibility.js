#!/usr/bin/env node
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const fixture = "https://margin.test";
const key = "margin_show_page_highlights";
const firstQuote = "An existing annotation";
const secondQuote = "A note while highlights are hidden";
const thirdQuote = "A standalone highlight while hidden";
const popup = fs.readFileSync(path.join(root, "src/popup/index.html"), "utf8");
const article = `<!doctype html><meta charset="utf-8"><title>Margin fixture</title>
  <p id="old">${firstQuote}</p><p id="new">${secondQuote}</p><p id="highlight-only">${thirdQuote}</p>
  <p><mark id="site-mark">Site highlight</mark></p>`;

async function select(page, selector, action) {
  await page.locator(selector).evaluate((element) => {
    const range = document.createRange();
    range.selectNodeContents(element);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    element.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  });
  await page.locator(action).click();
}

async function assertPaint(page, excerpt, shown) {
  await page.waitForFunction(({ excerpt, shown }) => {
    const mark = Array.from(document.querySelectorAll("mark.kb-comment-highlight"))
      .find((element) => element.textContent === excerpt);
    if (!mark) return false;
    const css = getComputedStyle(mark);
    if (shown) return css.backgroundColor !== "rgba(0, 0, 0, 0)" && css.pointerEvents !== "none";
    return css.backgroundColor === "rgba(0, 0, 0, 0)"
      && css.color === getComputedStyle(mark.parentElement).color
      && css.boxShadow === "none" && css.animationName === "none"
      && css.pointerEvents === "none" && css.padding === "0px";
  }, { excerpt, shown });
}

async function main() {
  const executablePath = process.env.MARGIN_TEST_CHROME;
  const browser = await chromium.launch({ headless: true, ...(executablePath && { executablePath }) });
  try {
    const context = await browser.newContext({ viewport: { width: 1100, height: 800 } });
    const storage = { margin_analytics_consent: { granted: true } };
    await context.exposeBinding("fixtureStorage", async ({ page }, operation, data) => {
      if (operation === "get") {
        const keys = Array.isArray(data) ? data : [data];
        return Object.fromEntries(keys.map((name) => [name, storage[name]]));
      }
      if (operation === "set") {
        const changes = {};
        for (const [name, newValue] of Object.entries(data)) {
          changes[name] = { oldValue: storage[name], newValue };
          storage[name] = newValue;
        }
        for (const target of context.pages()) {
          await target.evaluate((evt) => window.fixtureStorageChanged?.(evt), changes);
        }
      }
    });
    await context.addInitScript(() => {
      const listeners = [];
      window.fixtureStorageChanged = changes => listeners.forEach(listener => listener(changes, "local"));
      const chrome = window.chrome ||= {};
      chrome.storage = {
        onChanged: { addListener: listener => listeners.push(listener) },
        local: {
          get(keys, callback) {
            const value = window.fixtureStorage("get", keys);
            if (callback) value.then(callback);
            return value;
          },
          set: data => window.fixtureStorage("set", data),
          remove: async () => {},
        },
      };
      chrome.runtime = {
        id: "margin-fixture",
        getURL: resource => new URL("/" + resource, location.origin).href,
        onMessage: { addListener() {} },
        sendMessage: async (message, callback) => {
          const response = { ok: false, status: 503, bodyText: "null" };
          if (callback) callback(response);
          return response;
        },
      };
    });
    await context.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin !== fixture) return route.abort();
      if (url.pathname === "/src/popup/index.html") return route.fulfill({ contentType: "text/html", body: popup });
      if (url.pathname.startsWith("/src/") && url.pathname.endsWith(".js")) {
        return route.fulfill({ contentType: "text/javascript", path: path.join(root, url.pathname) });
      }
      if (url.pathname === "/article") return route.fulfill({
        contentType: "text/html", body: article + '<script src="/src/content/index.js"></script>',
      });
      return route.fulfill({ status: 404 });
    });

    const page = await context.newPage();
    await page.addInitScript(({ fixture, firstQuote }) => {
      const url = fixture + "/article";
      if (location.href !== url || localStorage.getItem("margin-fixture-seeded")) return;
      localStorage.setItem("margin-fixture-seeded", "1");
      localStorage.setItem("kb_comments_" + url, JSON.stringify([{
        id: 101, excerpt: firstQuote, text: "Existing note", sourceUrl: url,
        createdAt: "2026-01-01T12:00:00Z", replies: [],
      }]));
    }, { fixture, firstQuote });
    await page.goto(fixture + "/article");
    await assertPaint(page, firstQuote, true);

    const panel = await context.newPage();
    await panel.setViewportSize({ width: 372, height: 640 });
    await panel.goto(fixture + "/src/popup/index.html");
    const toggle = panel.getByRole("switch", { name: "显示网页高亮" });
    assert(await toggle.isVisible(), "The popup should expose a highlight switch without AI");
    assert(await toggle.isChecked(), "Existing installs show highlights by default");
    const switchFits = await toggle.evaluate(element => element.getBoundingClientRect().right <= innerWidth);
    assert(switchFits);
    await toggle.uncheck();
    await assertPaint(page, firstQuote, false);
    assert.equal(storage[key], false);
    assert.notEqual(await page.locator("#site-mark").evaluate(element => getComputedStyle(element).backgroundColor),
      "rgba(0, 0, 0, 0)");

    await page.locator("#kb-badge").click();
    await page.locator("#kb-cmt-101 .kb-cmt-quote").click();
    await assertPaint(page, firstQuote, false);
    await select(page, "#new", "#kb-bar-comment");
    await page.locator("#kb-cp-textarea").fill("Saved while hidden");
    await page.locator("#kb-cp-send-btn").click();
    await page.locator(".kb-cmt-card").getByText("Saved while hidden").waitFor();
    await assertPaint(page, secondQuote, false);
    await select(page, "#highlight-only", "#kb-bar-highlight");
    await assertPaint(page, thirdQuote, false);

    await page.reload();
    await assertPaint(page, secondQuote, false);
    await assertPaint(page, thirdQuote, false);
    await panel.reload();
    await panel.locator("#highlightSwitch:enabled").waitFor();
    assert.equal(await toggle.isChecked(), false);

    await toggle.check();
    for (const excerpt of [firstQuote, secondQuote, thirdQuote]) await assertPaint(page, excerpt, true);
    assert.equal(storage[key], true);
    await page.reload();
    await assertPaint(page, secondQuote, true);
    assert(await page.locator("#kb-badge").isVisible());
    console.log("PASS default, hide, save note and highlight, restore, and reload");
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
