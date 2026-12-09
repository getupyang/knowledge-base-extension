"use strict";

const BASE_KEY = "kb_api_base_override";
const TOKEN_KEY = "margin_pair_token";
const VAULT_KEY = "kb_vault_v1";
const PENDING_KEY = "kb_backup_pending";
const GENERATION_KEY = "kb_backup_restore_generation";
const VAULT_LOCK = "margin-portable-vault";
const DEFAULT_BASE = "http://localhost:8766";
const MAX_FILE_BYTES = 128 * 1024 * 1024;

const $ = id => document.getElementById(id);
const statusIds = { export: "export-status", restore: "restore-status" };
const countFormatter = new Intl.NumberFormat("zh-CN");
let preview = null;
const proofKey = "kb_portable_export_proof";
async function configureLegacyExport() {
  const platform = await chrome.runtime.getPlatformInfo();
  const generation = (await chrome.storage.local.get(GENERATION_KEY))[GENERATION_KEY];
  const eligible = platform.os === "mac" && !generation?.id;
  $("legacy-export-option").hidden = !eligible;
  $("include-legacy").checked = eligible;
}
const legacyOptionReady = configureLegacyExport();
$("include-legacy").addEventListener("change", () => { $("export-preview").hidden = true; });
let busy = false;
let recoveryBlocked = false;

function setStatus(area, message, kind = "") {
  const node = $(statusIds[area]);
  node.dataset.kind = kind;
  node.textContent = message;
}

async function portableRequest(path, { method = "POST", json, file } = {}) {
  const storage = await chrome.storage.local.get([BASE_KEY, TOKEN_KEY]);
  const base = new URL(storage[BASE_KEY] || DEFAULT_BASE);
  if (base.protocol !== "http:" || !["localhost", "127.0.0.1"].includes(base.hostname) ||
      base.username || base.password) throw new Error("本地 Margin 服务地址无效。");

  async function pair() {
    const response = await fetch(base.origin + "/pair", {
      method: "POST", cache: "no-store", signal: AbortSignal.timeout(5000),
    });
    if (response.status === 403) throw new Error("请在这台电脑上为 Margin 重新授权配对，再试一次。");
    if (!response.ok) throw new Error("请先安装并启动支持备份的 Margin 本地服务。");
    const data = await response.json();
    if (!data.token) throw new Error("无法与本地 Margin 服务配对。");
    await chrome.storage.local.set({ [TOKEN_KEY]: data.token });
    return data.token;
  }

  const body = json ? JSON.stringify(json) : file;
  const headers = {};
  if (json) headers["Content-Type"] = "application/json";
  if (file) headers["Content-Type"] = "application/octet-stream";
  const send = token => fetch(base.origin + "/backup/portable" + path, {
    method, body, headers: { ...headers, "X-Margin-Token": token },
    cache: "no-store", signal: AbortSignal.timeout(120000),
  });

  try {
    let response = await send(storage[TOKEN_KEY] || await pair());
    if (response.status === 401) response = await send(await pair());
    if (response.status === 404) throw new Error("此版本的本地 Margin 服务尚未提供备份功能，请更新后重试。");
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      const detail = data?.detail;
      throw new Error(typeof detail === "string" ? detail : `本地 Margin 服务返回错误（${response.status}）。`);
    }
    return response;
  } catch (error) {
    if (error.name === "TimeoutError" || error.name === "AbortError") {
      throw new Error("等待本地 Margin 服务超时，请重试。");
    }
    if (error instanceof TypeError) throw new Error("连接不到本地 Margin 服务，请启动后重试。");
    throw error;
  }
}

function renderCounts(nodeId, modules, zeroLabel = "暂无数据") {
  const list = $(nodeId);
  list.replaceChildren();
  for (const module of modules || []) {
    const row = document.createElement("li");
    row.textContent = `${module.name} · ${countFormatter.format(module.count)}`;
    list.append(row);
  }
  if (!list.childElementCount) {
    const row = document.createElement("li");
    row.textContent = zeroLabel;
    list.append(row);
  }
}

function renderExclusions(id, values) {
  const box = $(id);
  const list = box.querySelector("ul");
  list.replaceChildren();
  for (const value of values || []) {
    const row = document.createElement("li");
    row.textContent = value;
    list.append(row);
  }
  box.hidden = !list.childElementCount;
}

function download(response, filename) {
  return response.blob().then(blob => {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  });
}

function selectedMode() {
  return $("replace-mode").checked ? "replace" : "merge";
}

function renderControls() {
  const locked = busy || recoveryBlocked;
  for (const id of ["export-reading", "preview-export", "download-backup", "choose-file", "merge-mode", "replace-mode", "confirm-replace"]) {
    $(id).disabled = locked;
  }
  const replace = selectedMode() === "replace";
  $("replace-confirmation").hidden = !replace;
  $("apply-restore").textContent = replace ? "确认替换并恢复" : "确认合并并恢复";
  $("apply-restore").disabled = locked || !preview || (replace && !$("confirm-replace").checked);
  $("retry-restore").hidden = !recoveryBlocked;
  $("retry-restore").disabled = busy;
}

async function operate(area, message, action) {
  if (busy) return;
  busy = true;
  renderControls();
  setStatus(area, message);
  try {
    await action();
  } catch (error) {
    setStatus(area, error.message || "操作失败，请重试。", "error");
  } finally {
    busy = false;
    renderControls();
  }
}

async function checkedVault() {
  const storage = await chrome.storage.local.get([VAULT_KEY, PENDING_KEY]);
  if (storage[PENDING_KEY]) {
    recoveryBlocked = true;
    throw new Error("上次恢复还在核对，请先检查上次恢复。");
  }
  return storage[VAULT_KEY] || KBVaultCore.emptyVault();
}

async function exportData(kind) {
  const previewOnly = kind === "export-preview";
  const reading = kind === "reading";
  if (previewOnly) $("export-preview").hidden = true;
  await operate("export", previewOnly ? "正在统计备份内容…" : "正在生成文件…", async () => {
    const response = await navigator.locks.request(VAULT_LOCK, async () => {
      const vault = await checkedVault();
      await legacyOptionReady;
      const generation = (await chrome.storage.local.get(GENERATION_KEY))[GENERATION_KEY];
      if (!$("include-legacy").checked || generation?.id) {
        return portableRequest("/" + kind, { json: { vault } });
      }
      const proof = Array.from(crypto.getRandomValues(new Uint8Array(32)),
        byte => byte.toString(16).padStart(2, "0")).join("");
      await chrome.storage.local.set({ [proofKey]: proof });
      try {
        return await portableRequest("/" + kind, { json: { vault, profile_proof: proof } });
      } finally {
        await chrome.storage.local.remove(proofKey);
      }
    });
    if (previewOnly) {
      const data = await response.json();
      renderCounts("export-counts", data.modules);
      renderExclusions("export-exclusions", data.exclusions);
      $("export-scope").textContent = data.browser_scope === "verified_profile"
        ? "已核对此 Chrome 配置中的旧版网页记录。" : "";
      $("export-preview").hidden = false;
      setStatus("export", "");
    } else {
      const stamp = new Date().toISOString().replace(/[:.]/g, "-");
      const name = reading ? `margin-reading-${stamp}.md` : `margin-${stamp}.marginbackup`;
      await download(response, name);
      setStatus("export", "已开始保存文件。", "success");
    }
  });
}

async function previewFile(files) {
  if (busy || recoveryBlocked || !files?.length) return;
  preview = null;
  $("restore-preview").hidden = true;
  $("open-notebook").hidden = true;
  $("merge-mode").checked = true;
  $("confirm-replace").checked = false;

  await operate("restore", "正在校验备份文件…", async () => {
    if (files.length !== 1) throw new Error("请一次选择一个完整备份文件。");
    const [file] = files;
    if (!file.size || file.size > MAX_FILE_BYTES) throw new Error("文件为空或超过 128 MB。");
    if (/\.(json|md)$/i.test(file.name)) throw new Error("请选择新版 Margin 完整备份（.marginbackup）。");
    const localVault = await navigator.locks.request(VAULT_LOCK, checkedVault);
    const data = await (await portableRequest("/preview", { file })).json();
    if (!/^[a-f0-9]{64}$/.test(data.preview_id || "") || !data.options?.includes("merge")) {
      throw new Error("无法读取备份的恢复方案。");
    }
    const local = KBVaultCore.stats(localVault);
    const localCounts = new Map((data.local_modules || []).map(({ name, count }) => [name, count]));
    localCounts.set("独立高亮与锚点", local.highlights);
    localCounts.set("浏览器批注镜像", local.comments);
    const localModules = Array.from(localCounts, ([name, count]) => ({ name, count })).filter(module => module.count);
    renderCounts("restore-counts", data.modules);
    renderCounts("local-counts", localModules, "这台电脑还没有可替换的记录");
    renderExclusions("restore-exclusions", data.exclusions);
    $("restore-filename").textContent = file.name;
    const time = new Date(data.created_at);
    const formatted = Number.isNaN(time.getTime()) ? "" : new Intl.DateTimeFormat("zh-CN", {
      dateStyle: "medium", timeStyle: "short",
    }).format(time);
    $("restore-meta").textContent = [`格式版本 ${data.version}`, formatted].filter(Boolean).join(" · ");
    $("replace-option").hidden = !data.options.includes("replace");
    $("restore-preview").hidden = false;
    preview = { id: data.preview_id, localVaultJson: JSON.stringify(localVault) };
    setStatus("restore", "校验通过。请选择恢复方式。", "success");
  });
}

async function transactionStatus(id) {
  return (await portableRequest(`/transaction/${id}`, { method: "GET" })).json();
}

// Runs under the same lock as vault mirrors. The write that opens the fence also records
// the final generation, so a content tab can only hydrate the committed browser state.
async function reconcile(pending, confirmed) {
  const id = pending.id;
  let result = confirmed || await transactionStatus(id);
  if (result.status === "prepared" || result.status === "unknown") {
    try {
      await portableRequest("/abort", { json: { transaction_id: id } });
    } catch {
      // Commit may already have reached the backend even when the response was interrupted.
    }
    result = await transactionStatus(id);
  }
  if (result.status === "committed" && pending.staged) {
    const previous = (await chrome.storage.local.get(GENERATION_KEY))[GENERATION_KEY];
    const replaceId = pending.mode === "replace" ? id : (previous?.replaceId || (previous?.mode === "replace" ? previous.id : null));
    await chrome.storage.local.set({
      [PENDING_KEY]: null,
      [GENERATION_KEY]: { id, mode: pending.mode, replaceId },
    });
  } else if (result.status === "aborted") {
    await chrome.storage.local.set({ [VAULT_KEY]: pending.previousVault, [PENDING_KEY]: null });
  } else {
    throw new Error("暂时无法确认恢复结果。重新连接本地服务后，请检查上次恢复。");
  }
  recoveryBlocked = false;
  return result;
}

function showRecoveryState(result) {
  $("restore-preview").hidden = true;
  preview = null;
  if (result?.status === "committed") {
    const paused = result.paused_jobs > 0 ? ` ${result.paused_jobs} 项结果待确认的任务已暂停。` : "";
    setStatus("restore", "恢复完成。已打开的网页刷新后可查看划线和批注。" + paused, "success");
    $("open-notebook").hidden = false;
  } else if (result?.status === "aborted") {
    setStatus("restore", "上次恢复已回滚。此电脑的数据已恢复到操作前。");
  } else {
    setStatus("restore", "");
  }
}

async function recoverPending() {
  return navigator.locks.request(VAULT_LOCK, async () => {
    const pending = (await chrome.storage.local.get(PENDING_KEY))[PENDING_KEY];
    if (!pending) {
      recoveryBlocked = false;
      return null;
    }
    recoveryBlocked = true;
    return reconcile(pending);
  });
}

async function applyRestore() {
  if (!preview || busy || recoveryBlocked) return;
  const mode = selectedMode();
  if (mode === "replace" && !$("confirm-replace").checked) return;
  const id = preview.id;
  await operate("restore", "正在创建还原点并应用备份，请保留此页…", async () => {
    await navigator.locks.request(VAULT_LOCK, async () => {
      const previousVault = await checkedVault();
      if (mode === "replace" && JSON.stringify(previousVault) !== preview.localVaultJson) {
        showRecoveryState(null);
        throw new Error("此电脑的浏览器数据已变化。请重新选择备份，确认新的替换范围。");
      }
      let pending = { id, mode, previousVault, staged: false };
      await chrome.storage.local.set({ [PENDING_KEY]: pending });
      recoveryBlocked = true;
      let confirmed;
      try {
        const prepared = await (await portableRequest("/prepare", {
          json: { preview_id: id, mode, vault: pending.previousVault },
        })).json();
        if (prepared.transaction_id !== id || !prepared.vault?.pages) {
          throw new Error("本地服务返回了无效的恢复数据。");
        }
        const staged = { ...pending, staged: true };
        await chrome.storage.local.set({ [VAULT_KEY]: prepared.vault, [PENDING_KEY]: staged });
        pending = staged;
        confirmed = await (await portableRequest("/commit", { json: { transaction_id: id } })).json();
        if (confirmed.status !== "committed") throw new Error("等待确认恢复结果。");
      } catch (error) {
        const result = await reconcile(pending);
        showRecoveryState(result);
        if (result.status === "aborted") throw new Error(`恢复已回滚。原因：${error.message}`);
        return;
      }
      showRecoveryState(await reconcile(pending, confirmed));
    });
  });
}

$("export-reading").addEventListener("click", () => exportData("reading"));
$("preview-export").addEventListener("click", () => exportData("export-preview"));
$("download-backup").addEventListener("click", () => exportData("export"));
$("choose-file").addEventListener("click", () => $("backup-file").click());
$("backup-file").addEventListener("change", event => {
  const files = Array.from(event.target.files);
  event.target.value = "";
  previewFile(files);
});
$("apply-restore").addEventListener("click", applyRestore);
$("retry-restore").addEventListener("click", () => operate(
  "restore", "正在检查上次恢复…", async () => showRecoveryState(await recoverPending()),
));
for (const id of ["merge-mode", "replace-mode", "confirm-replace"]) {
  $(id).addEventListener("change", () => {
    if (id !== "confirm-replace") $("confirm-replace").checked = false;
    renderControls();
  });
}

const drop = $("drop-area");
for (const eventName of ["dragover", "drop"]) {
  document.addEventListener(eventName, event => {
    if (event.dataTransfer?.types?.includes("Files")) event.preventDefault();
  });
}
drop.addEventListener("dragover", event => {
  if (!event.dataTransfer?.types?.includes("Files")) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = busy || recoveryBlocked ? "none" : "copy";
  drop.classList.toggle("is-dragging", !busy && !recoveryBlocked);
});
drop.addEventListener("dragleave", event => {
  if (!event.relatedTarget || !drop.contains(event.relatedTarget)) drop.classList.remove("is-dragging");
});
drop.addEventListener("drop", event => {
  event.preventDefault();
  drop.classList.remove("is-dragging");
  previewFile(Array.from(event.dataTransfer.files));
});

window.addEventListener("beforeunload", event => {
  if (busy && recoveryBlocked) event.preventDefault();
});
if (location.hash === "#restore") {
  $("restore-title").focus();
}
operate("restore", "", async () => showRecoveryState(await recoverPending()));
