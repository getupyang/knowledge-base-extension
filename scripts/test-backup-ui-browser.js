#!/usr/bin/env node
// Verify the packaged extension in a disposable Chrome profile. Every API response
// is synthetic. The browser proxy prevents any contact with the running Margin engine.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");

const worktree = path.resolve(__dirname, "..");
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "margin-backup-ui-"));
const archiveDir = path.join(profile, "extension");
const chromePath = process.env.MARGIN_TEST_CHROME || chromium.executablePath();
const browserApi = "http://localhost:21766";
const generationKey = "kb_backup_restore_generation";
const vaultKey = "kb_vault_v1";
const pendingKey = "kb_backup_pending";

const empty = { version: 1, pages: {} };
const restored = { version: 1, pages: {
  "https://margin.test/note": { title: "Synthetic", comments: [], highlights: [{ excerpt: "portable fixture" }] },
} };
const modules = [{ name: "批注", count: 2 }, { name: "画像和项目", count: 3 }];
const oldEngineNotice = "浏览器部分仅含扩展已保存的记录。旧版仅留在网站本地的划线可能未包含。";
const fileOmission = "2 条旧记录缺少原关联，未纳入此备份。";
let idCounter = 0;
let pairCount = 0;
let commitOutcome = "success";
const states = new Map();
const restoreModes = [];
const exportRequests = [];

async function routeEngine(route) {
  const request = route.request();
  const pathname = new URL(request.url()).pathname;
  const body = () => request.postDataJSON();
  if (["/backup/portable/export-preview", "/backup/portable/reading", "/backup/portable/export"].includes(pathname)) {
    exportRequests.push({ path: pathname, body: body() });
  }
  if (pathname === "/pair") {
    pairCount++;
    return route.fulfill({ json: { token: "synthetic-pair" } });
  }
  if (pathname === "/health") return route.fulfill({ json: { ok: true, api_schema: 1 } });
  if (pathname === "/config") return route.fulfill({ json: { ai: { available: {} } } });
  if (pathname.startsWith("/notebook/") && request.url().startsWith(browserApi) &&
      request.headers()["x-margin-token"] !== "synthetic-pair") {
    return route.fulfill({ status: 401, json: {} });
  }
  if (pathname === "/notebook/overview") return route.fulfill({ json: { comment_count: 0, page_count: 0 } });
  if (pathname === "/notebook/profile") return route.fulfill({ json: {} });
  if (pathname === "/notebook/diary") return route.fulfill({ json: { items: [] } });
  if (pathname === "/backup/portable/export-preview") {
    assert.ok(body().vault);
    return route.fulfill({ json: { modules, exclusions: [oldEngineNotice, fileOmission] } });
  }
  if (pathname === "/backup/portable/reading") {
    return route.fulfill({ contentType: "text/markdown", body: "# 合成阅读记录" });
  }
  if (pathname === "/backup/portable/export") {
    return route.fulfill({ contentType: "application/zip", body: "synthetic complete" });
  }
  if (pathname === "/backup/portable/preview") {
    if (request.postData() === "broken") return route.fulfill({ status: 400, json: { detail: "备份已损坏。" } });
    const id = String(++idCounter).padStart(64, "0");
    return route.fulfill({ json: {
      preview_id: id, version: 1, created_at: "2026-12-09T01:00:00Z", modules,
      local_modules: [{ name: "本机批注", count: 1 }], options: ["merge", "replace"],
      exclusions: [oldEngineNotice, fileOmission],
    } });
  }
  if (pathname === "/backup/portable/prepare") {
    const data = body();
    assert.equal(request.headers()["x-margin-token"], "synthetic-pair");
    restoreModes.push(data.mode);
    states.set(data.preview_id, "prepared");
    return route.fulfill({ json: { transaction_id: data.preview_id, vault: restored } });
  }
  if (pathname === "/backup/portable/commit") {
    if (commitOutcome === "rejected") return route.fulfill({ status: 500, json: { detail: "合成提交失败" } });
    states.set(body().transaction_id, "committed");
    if (commitOutcome === "lost-reply") return route.abort("failed");
    return route.fulfill({ json: { status: "committed", paused_jobs: 2 } });
  }
  if (pathname === "/backup/portable/abort") {
    states.set(body().transaction_id, "aborted");
    return route.fulfill({ json: { status: "aborted" } });
  }
  if (pathname.startsWith("/backup/portable/transaction/")) {
    return route.fulfill({ json: { status: states.get(pathname.split("/").at(-1)) || "unknown" } });
  }
  return route.fulfill({ status: 404, json: {} });
}

function file(body, name = "synthetic.marginbackup") {
  return { name, mimeType: "application/octet-stream", buffer: Buffer.from(body) };
}

async function main() {
  execFileSync("python3", ["scripts/build-store-zip"], { cwd: worktree });
  execFileSync("unzip", ["-q", path.join(worktree, "dist", `margin-v${require("../manifest.json").version}.zip`), "-d", archiveDir]);
  const context = await chromium.launchPersistentContext(path.join(profile, "profile"), {
    executablePath: chromePath, headless: true, ignoreDefaultArgs: ["--disable-extensions"],
    args: ["--enable-unsafe-extension-debugging", "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>"],
  });
  try {
    const client = await context.browser().newBrowserCDPSession();
    const { id } = await client.send("Extensions.loadUnpacked", { path: archiveDir });
    const origin = `chrome-extension://${id}`;
    await context.route("**://localhost:21766/**", routeEngine);
    await context.route("**://localhost:8766/**", routeEngine);
    const popup = await context.newPage();
    await popup.goto(origin + "/src/popup/index.html");
    await popup.evaluate(async ({ browserApi, empty }) => {
      await chrome.storage.local.set({ kb_api_base_override: browserApi, margin_pair_token: "synthetic-pair", kb_vault_v1: empty });
    }, { browserApi, empty });

    const [backup] = await Promise.all([
      context.waitForEvent("page"),
      popup.getByRole("link", { name: "备份与恢复" }).click(),
    ]);
    await backup.getByRole("heading", { name: "备份与恢复" }).waitFor();
    await popup.close();
    await backup.setViewportSize({ width: 360, height: 800 });
    assert.equal(await backup.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.equal(await backup.locator("#include-legacy").count(), 0);
    await backup.evaluate(() => {
      window.proofWrites = [];
      chrome.storage.onChanged.addListener((changes, area) => {
        if (area === "local" && changes.kb_portable_export_proof) window.proofWrites.push(true);
      });
    });

    await backup.getByRole("button", { name: "查看备份内容" }).click();
    await backup.locator("#export-exclusions").getByText(fileOmission).waitFor();
    assert.deepEqual(await backup.locator("#export-exclusions li").allTextContents(), [fileOmission]);
    for (const [label, extension] of [["导出阅读记录", ".md"], ["下载完整备份", ".marginbackup"]]) {
      const [download] = await Promise.all([
        backup.waitForEvent("download"),
        backup.getByRole("button", { name: label }).click(),
      ]);
      assert.ok(download.suggestedFilename().endsWith(extension));
    }
    assert.deepEqual(exportRequests, ["export-preview", "reading", "export"].map(type => ({
      path: "/backup/portable/" + type, body: { vault: empty },
    })));
    assert.deepEqual(await backup.evaluate(() => window.proofWrites), []);

    await backup.locator("#backup-file").setInputFiles(file("broken"));
    await backup.getByText("备份已损坏。").waitFor();
    assert.equal(await backup.locator("#restore-preview").isVisible(), false);

    const [picker] = await Promise.all([
      backup.waitForEvent("filechooser"),
      backup.getByRole("button", { name: "选择备份文件" }).click(),
    ]);
    await picker.setFiles(file("complete"));
    await backup.getByText("校验通过。请选择恢复方式。").waitFor();
    assert.deepEqual(await backup.locator("#restore-exclusions li").allTextContents(), [fileOmission]);
    assert.equal(await backup.locator("#merge-mode").isChecked(), true);
    await backup.getByRole("button", { name: "确认合并并恢复" }).click();
    await backup.getByText("恢复完成。", { exact: false }).waitFor();
    await backup.getByText("2 项结果待确认的任务已暂停。", { exact: false }).waitFor();
    assert.equal(restoreModes.at(-1), "merge");
    const afterMerge = await backup.evaluate(async keys => chrome.storage.local.get(keys), [vaultKey, generationKey, pendingKey]);
    assert.deepEqual(afterMerge[vaultKey], restored);
    assert.equal(afterMerge[generationKey].mode, "merge");
    assert.equal(afterMerge[pendingKey], null);

    commitOutcome = "rejected";
    const transfer = await backup.evaluateHandle(() => {
      const data = new DataTransfer();
      data.items.add(new File(["complete"], "second.marginbackup", { type: "application/octet-stream" }));
      return data;
    });
    await backup.locator("#drop-area").dispatchEvent("drop", { dataTransfer: transfer });
    await backup.getByText("校验通过。请选择恢复方式。").waitFor();
    await backup.getByText("替换此电脑的数据", { exact: true }).click();
    assert.equal(await backup.getByRole("button", { name: "确认替换并恢复" }).isEnabled(), false);
    await backup.locator("#confirm-replace").check();
    await backup.getByRole("button", { name: "确认替换并恢复" }).click();
    await backup.getByText("恢复已回滚。原因：合成提交失败").waitFor();
    assert.equal(restoreModes.at(-1), "replace");
    const afterFailure = await backup.evaluate(async keys => chrome.storage.local.get(keys), [vaultKey, generationKey, pendingKey]);
    assert.deepEqual(afterFailure, afterMerge);

    commitOutcome = "lost-reply";
    await backup.locator("#backup-file").setInputFiles(file("complete"));
    await backup.getByText("校验通过。请选择恢复方式。").waitFor();
    await backup.getByRole("button", { name: "确认合并并恢复" }).click();
    await backup.getByText("恢复完成。", { exact: false }).waitFor();
    const afterLostReply = await backup.evaluate(async keys => chrome.storage.local.get(keys), [vaultKey, generationKey, pendingKey]);
    assert.deepEqual(afterLostReply[vaultKey], restored);
    assert.notEqual(afterLostReply[generationKey].id, afterMerge[generationKey].id);
    assert.equal(afterLostReply[pendingKey], null);

    await backup.evaluate(() => chrome.storage.local.remove("margin_pair_token"));
    const pairsBeforeNotebook = pairCount;
    const extensionNotebook = await context.newPage();
    await extensionNotebook.goto(origin + "/src/notebook/index.html");
    const [fromNotebook] = await Promise.all([
      context.waitForEvent("page"),
      extensionNotebook.getByRole("button", { name: "从备份恢复" }).click(),
    ]);
    await fromNotebook.waitForURL("**/src/backup/index.html#restore");
    assert.ok(pairCount > pairsBeforeNotebook);

    await context.route("http://localhost:8765/notebook/**", route => {
      const url = new URL(route.request().url());
      const filename = url.pathname.split("/").at(-1) || "index.html";
      const contentType = filename.endsWith(".js") ? "application/javascript" : filename.endsWith(".css") ? "text/css" : "text/html";
      return route.fulfill({ contentType, path: path.join(archiveDir, "src/notebook", filename) });
    });
    const localNotebook = await context.newPage();
    await localNotebook.goto("http://localhost:8765/notebook/");
    const [fromLocal] = await Promise.all([
      context.waitForEvent("page"),
      localNotebook.getByRole("button", { name: "从备份恢复" }).click(),
    ]);
    await fromLocal.waitForURL("**/src/backup/index.html#restore");

    console.log("PASS packaged Chrome UI: both notebook entry points, downloads, corrupted input, file picker/drop, merge, replace confirmation, failed commit rollback, lost commit response");
  } finally {
    await context.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => {
  fs.rmSync(profile, { recursive: true, force: true });
});
