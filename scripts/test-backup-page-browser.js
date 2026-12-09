#!/usr/bin/env node
// Portable page data in a real MV3 extension on synthetic pages and a private browser profile.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

const A = "https://margin-backup.example/article-a";
const B = "https://margin-backup.example/article-b";
const when = "2026-01-01T10:00:00.000Z";
const oldNote = {
  id: 19, excerpt: "Destination quote", text: "Destination note", createdAt: when,
  replies: [{ id: 99, text: "Destination reply", isAI: true, createdAt: when }],
};
const restoredNote = {
  id: 19, agentCommentId: 37, clientCaptureId: "synthetic-origin-capture",
  sourceUrl: A, pageKey: A, pageIdentityVersion: 2, excerpt: "Imported quote",
  text: "Imported note", createdAt: when,
  replies: [{ id: 81, backendReplyId: 91, text: "Imported correct reply", isAI: true, createdAt: when }],
};
function highlight(id, excerpt, paragraph) {
  const xpath = `/html/body/article/p[${paragraph}]/text()[1]`;
  return {
    id, excerpt, createdAt: when,
    position: { startXPath: xpath, startOffset: 0, endXPath: xpath, endOffset: excerpt.length },
  };
}
const stationaryVault = {
  version: 1,
  pages: { [A]: { title: "Imported article", comments: [restoredNote], highlights: [highlight(101, "Independent imported anchor", 3)] } },
};
const html = `<!doctype html><title>Synthetic article</title><article>
  <p>Destination quote</p><p>Imported quote</p><p>Independent imported anchor</p>
  <p>Destination independent anchor</p><p>Attempt during pending restore</p>
</article>`;

async function main() {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "margin-portable-page-"));
  const root = path.join(__dirname, "..");
  const extension = path.join(scratch, "extension");
  fs.mkdirSync(extension);
  for (const entry of ["manifest.json", "src", "assets"]) {
    fs.cpSync(path.join(root, entry), path.join(extension, entry), { recursive: true });
  }
  const bgPath = path.join(extension, "src", "background", "index.js");
  const bgCode = fs.readFileSync(bgPath, "utf8").replaceAll(/http:\/\/(?:localhost|127\.0\.0\.1):8766/g, "http://127.0.0.1:9");
  fs.writeFileSync(bgPath, bgCode);
  let context;
  try {
    context = await chromium.launchPersistentContext(path.join(scratch, "profile"), {
      headless: true,
      executablePath: process.env.MARGIN_TEST_CHROME || undefined,
      ignoreDefaultArgs: ["--disable-extensions"],
      args: ["--enable-unsafe-extension-debugging", "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>"],
    });
    await context.route("https://margin-backup.example/**", route => route.fulfill({ contentType: "text/html", body: html }));
    const cdp = await context.browser().newBrowserCDPSession();
    await cdp.send("Extensions.loadUnpacked", { path: extension });
    await cdp.detach();
    const worker = context.serviceWorkers()[0] || await context.waitForEvent("serviceworker", { timeout: 15000 });
    const setStorage = data => worker.evaluate(values => chrome.storage.local.set(values), data);
    const seedPage = async (page, url) => {
      await page.addInitScript(({ note, anchor }) => {
        if (localStorage.getItem("synthetic-fixture:" + location.href)) return;
        localStorage.setItem("kb_comments_" + location.href, JSON.stringify([note]));
        localStorage.setItem("kb_highlights_" + location.href, JSON.stringify([anchor]));
        localStorage.setItem("synthetic-fixture:" + location.href, "seeded");
      }, { note: oldNote, anchor: highlight(61, "Destination independent anchor", 4) });
      await page.goto(url);
    };
    await setStorage({ kb_backup_pending: { id: "merge-1" }, kb_vault_v1: stationaryVault });
    const other = await context.newPage();
    await seedPage(other, B);
    await other.close();
    const page = await context.newPage();
    await seedPage(page, A);
    await page.waitForSelector("#kb-comment-style", { state: "attached" });
    const response = await worker.evaluate(async () => {
      const tabs = await chrome.tabs.query({});
      const destination = tabs.reduce((latest, tab) => tab.id > latest.id ? tab : latest);
      return chrome.tabs.sendMessage(destination.id, { type: "HIGHLIGHT_AND_SAVE", excerpt: "Attempt during pending restore" });
    });
    assert.deepEqual(response, { ok: false });
    assert.equal(await page.locator("mark.kb-comment-highlight").count(), 0);
    assert.equal(await page.evaluate(() => Object.keys(localStorage).some(key => key.startsWith("kb_backup_applied_"))), false);
    await setStorage({ kb_backup_pending: null, kb_backup_restore_generation: { id: "merge-1", mode: "merge" } });
    await page.waitForFunction(() => [...document.querySelectorAll("mark.kb-comment-highlight")]
      .some(node => node.textContent === "Independent imported anchor"));
    await page.locator("#kb-badge").click();
    const imported = page.locator("#kb-cmt-19");
    assert.match(await imported.innerText(), /Imported correct reply/);
    assert.doesNotMatch(await imported.innerText(), /Destination reply/);
    const cards = page.locator(".kb-cmt-card");
    assert.equal(await cards.count(), 2);
    assert.match(await cards.last().innerText(), /Destination note[\s\S]*Destination reply/);
    await page.reload();
    await page.waitForSelector("#kb-badge");
    await page.locator("#kb-badge").click();
    assert.equal(await cards.count(), 2);
    assert.equal(await page.locator("mark.kb-comment-highlight").filter({ hasText: /^Independent imported anchor$/ }).count(), 1);
    await setStorage({
      kb_backup_pending: null, kb_vault_v1: stationaryVault,
      kb_backup_restore_generation: { id: "replace-2", mode: "replace", replaceId: "replace-2" },
    });
    await page.waitForFunction(() => ![...document.querySelectorAll("mark.kb-comment-highlight")]
      .some(node => node.textContent === "Destination independent anchor"));
    assert.equal(await cards.count(), 1);
    await setStorage({ kb_backup_restore_generation: { id: "merge-3", mode: "merge", replaceId: "replace-2" } });
    await page.goto(B);
    await page.waitForFunction(() => JSON.parse(localStorage.getItem("kb_backup_applied_v1:" + location.href) || "null")?.id === "merge-3");
    assert.equal(await page.locator("mark.kb-comment-highlight").count(), 0);
    assert.equal(await page.locator(".kb-cmt-card").count(), 0);
    console.log("Verified portable anchor and reply hydration, pending write rejection, merge ID collision, reload idempotency, and lazy replacement across a later merge.");
  } finally {
    await context?.close();
    fs.rmSync(scratch, { recursive: true, force: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
