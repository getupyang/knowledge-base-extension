#!/usr/bin/env node
// 2A.2 characterization：content↔background RPC 现状（场景清单 A 组的 background 半边）
// 覆盖成功、后端不可用、超时、备份期写入隔离和镜像写入失败。
// 纯 node，chrome/fetch 全 mock，不碰真实服务。

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..");

// ── chrome mock ──
const listeners = { onMessage: [] };
const storageData = new Map();
const createdTabs = [];
// 预置配对 token（3.3）：kbEngineFetch 应把它附到每个引擎请求头上
storageData.set("margin_pair_token", "test-pair-token");
let storageFailure = null;

global.chrome = {
  runtime: {
    id: "test-extension-id",
    onMessage: { addListener: (fn) => listeners.onMessage.push(fn) },
    onInstalled: { addListener: () => {} },
    onStartup: { addListener: () => {} },
  },
  storage: {
    local: {
      get: (keys, cb) => {
        const out = {};
        for (const k of Array.isArray(keys) ? keys : [keys]) {
          if (storageData.has(k)) out[k] = storageData.get(k);
        }
        if (cb) return void cb(out);
        return Promise.resolve(out);
      },
      set: (obj) => {
        if (storageFailure) return Promise.reject(new Error(storageFailure));
        for (const [k, v] of Object.entries(obj)) storageData.set(k, v);
        return Promise.resolve();
      },
    },
  },
  contextMenus: {
    removeAll: (cb) => cb && cb(),
    create: () => {},
    onClicked: { addListener: () => {} },
  },
  tabs: {
    sendMessage: () => Promise.resolve(),
    create: tab => createdTabs.push(tab),
  },
};
global.chrome.runtime.getURL = path => "chrome-extension://test-extension-id/" + path;
Object.defineProperty(global, "navigator", {
  configurable: true,
  value: { locks: { request: async (_name, operation) => operation() } },
});

// ── fetch mock：按 URL 路由，可编程 ──
let fetchLog = [];
let fetchImpl = null;
global.fetch = async (url, opts = {}) => {
  fetchLog.push({ url: String(url), opts });
  return fetchImpl(String(url), opts);
};
const jsonResp = (body, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  statusText: status === 200 ? "OK" : `HTTP ${status}`,
  json: async () => body,
  text: async () => JSON.stringify(body),
});
// /client-error 诊断上报永远吞掉，与产品语义一致（诊断失败不影响主流程）
const routeClientError = (url) => url.includes("/client-error") ? jsonResp({}) : null;

// ── 加载 background（importScripts → require vault-core）──
global.importScripts = (p) => {
  global.KBVaultCore = require(path.join(ROOT, p));
};
vm.runInThisContext(
  fs.readFileSync(path.join(ROOT, "src", "background", "index.js"), "utf8"),
  { filename: "background/index.js" }
);
assert.strictEqual(listeners.onMessage.length, 1, "onMessage 应注册且仅注册一个监听器");

// 这些消息的处理是异步回包，监听器必须 return true——否则 Chrome 会提前关闭
// sendResponse 通道（Codex review #6：mock 不许吞掉这个契约）
const ASYNC_TYPES = new Set(["VAULT_MIRROR", "BACKUP_RESTORE_PAGE", "SAVE_TO_NOTION", "UPSERT_NOTION_PAGE", "CALL_AI", "API_FETCH"]);

function send(msg, sender = { id: "test-extension-id" }) {
  return new Promise((resolve, reject) => {
    const ret = listeners.onMessage[0](msg, sender, resolve);
    if (ASYNC_TYPES.has(msg.type) && ret !== true) {
      reject(new Error(`${msg.type} 监听器未 return true——真实 Chrome 中异步 sendResponse 会失效`));
    }
  });
}

const realSetTimeout = global.setTimeout;
let failures = 0;
async function check(name, fn) {
  fetchLog = [];
  try {
    await fn();
    console.log(`  [PASS] ${name}`);
  } catch (err) {
    failures += 1;
    console.log(`  [FAIL] ${name}: ${err.message}`);
  } finally {
    global.setTimeout = realSetTimeout;
    storageFailure = null;
  }
}

(async () => {
  console.log("== 2A.2 background RPC characterization ==");

  await check("A0 PING → pong（通道存活探测）", async () => {
    assert.deepStrictEqual(await send({ type: "PING" }), { pong: true });
  });

  await check("A8 埋点同意闸门：未同意时 telemetry 不出门（4.4 Chrome 政策）", async () => {
    fetchImpl = () => { throw new Error("不应发出任何网络请求"); };
    const r = await send({ type: "API_FETCH", path: "/telemetry/events", options: { method: "POST" } });
    assert.strictEqual(r.status, 202, "未同意时应本地扣住（202 held）");
    assert.strictEqual(fetchLog.length, 0, "未同意时不应有任何网络请求");
  });

  await check("A8b 埋点同意闸门：同意后正常放行", async () => {
    storageData.set("margin_analytics_consent", { granted: true, ts: "2026-08-18" });
    fetchImpl = (url) => routeClientError(url) || jsonResp({ ok: true });
    const r = await send({ type: "API_FETCH", path: "/telemetry/events", options: { method: "POST" } });
    assert.strictEqual(r.ok, true);
    assert.ok(fetchLog.some((f) => f.url.includes("/telemetry/events")), "同意后事件应真实发出");
    storageData.delete("margin_analytics_consent");
  });

  await check("A5 发件人校验：非本扩展消息被忽略（认证协议 §6）", async () => {
    let responded = false;
    const ret = listeners.onMessage[0]({ type: "PING" }, { id: "evil-extension" }, () => { responded = true; });
    assert.notStrictEqual(ret, true, "陌生发件人不应拿到异步通道");
    assert.strictEqual(responded, false, "陌生发件人不应收到任何响应");
  });

  await check("A6 API_FETCH 代理成功：转发路径/方法/响应体", async () => {
    fetchImpl = (url, opts) => {
      const ce = routeClientError(url);
      if (ce) return ce;
      assert.ok(url === "http://localhost:8766/comments?page_url=x", `代理 URL 错误：${url}`);
      assert.strictEqual(opts.method, "GET");
      // 3.3：background 必须附配对 token（Codex review #6 指出的盲区）
      assert.strictEqual(opts.headers["X-Margin-Token"], "test-pair-token", "代理请求应带配对 token");
      return jsonResp([{ id: 1 }]);
    };
    const r = await send({ type: "API_FETCH", path: "/comments?page_url=x", options: { method: "GET" } });
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.bodyText, JSON.stringify([{ id: 1 }]));
  });

  await check("A7 API_FETCH 后端不可用：__error 明确传回（不静默）", async () => {
    fetchImpl = (url) => {
      const ce = routeClientError(url);
      if (ce) return ce;
      throw new Error("Failed to fetch");
    };
    const r = await send({ type: "API_FETCH", path: "/health", options: {} });
    assert.strictEqual(r.__error, "Failed to fetch");
  });

  await check("A1 保存成功：SAVE_TO_NOTION → 后端 200 → {success:true}", async () => {
    fetchImpl = (url) =>
      routeClientError(url) || jsonResp({ success: true });
    const res = await send({
      type: "SAVE_TO_NOTION",
      data: { title: "t", url: "u", platform: "博客", excerpt: "e", thought: "th" },
    });
    assert.deepStrictEqual(res, { success: true });
    assert.ok(fetchLog[0].url.includes("/captures/save"), "应打到 /captures/save");
  });

  await check("A2 后端不可用：连接被拒 → {success:false} 明确报错（不静默）", async () => {
    fetchImpl = (url) => {
      const ce = routeClientError(url);
      if (ce) return ce;
      throw new Error("Failed to fetch");
    };
    const res = await send({ type: "SAVE_TO_NOTION", data: { title: "t", url: "u" } });
    assert.strictEqual(res.success, false);
    assert.strictEqual(res.error, "Failed to fetch");
  });

  await check("A2b 后端 500：→ {success:false} 错误信息含状态码", async () => {
    fetchImpl = (url) => routeClientError(url) || jsonResp({}, 500);
    const res = await send({ type: "SAVE_TO_NOTION", data: { title: "t", url: "u" } });
    assert.strictEqual(res.success, false);
    assert.ok(res.error.includes("HTTP 500"), `错误应含 HTTP 500，实际：${res.error}`);
  });

  await check("A1b CALL_AI 成功：创建评论 → 轮询到 agent 回复 → 返回内容", async () => {
    global.setTimeout = (fn) => realSetTimeout(fn, 0); // 压缩 3s 轮询间隔
    fetchImpl = (url, opts) => {
      const ce = routeClientError(url);
      if (ce) return ce;
      if (opts.method === "POST") return jsonResp({ id: 42 });
      return jsonResp({ replies: [{ author: "agent", content: "回复内容" }] });
    };
    const res = await send({
      type: "CALL_AI",
      data: { systemPrompt: "sp", messages: [{ content: "问题" }] },
    });
    assert.deepStrictEqual(res, { success: true, reply: "回复内容" });
  });

  await check("A2c CALL_AI 创建失败：后端非 2xx → 明确报'agent_api 创建失败'", async () => {
    fetchImpl = (url) => routeClientError(url) || jsonResp({}, 503);
    const res = await send({ type: "CALL_AI", data: { systemPrompt: "", messages: [] } });
    assert.strictEqual(res.success, false);
    assert.strictEqual(res.error, "agent_api 创建失败");
  });

  await check("A3 CALL_AI 超时：100 次轮询无回复 → 明确报'agent 响应超时'", async () => {
    global.setTimeout = (fn) => realSetTimeout(fn, 0);
    fetchImpl = (url, opts) => {
      const ce = routeClientError(url);
      if (ce) return ce;
      if (opts.method === "POST") return jsonResp({ id: 43 });
      return jsonResp({ replies: [] });
    };
    const res = await send({ type: "CALL_AI", data: { systemPrompt: "", messages: [] } });
    assert.strictEqual(res.success, false);
    assert.strictEqual(res.error, "agent 响应超时");
    const polls = fetchLog.filter((f) => f.url.includes("/comments/43"));
    assert.strictEqual(polls.length, 100, `应轮询 100 次，实际 ${polls.length}`);
  });

  await check("A4a VAULT_MIRROR 成功：镜像写入 storage 且回 {success:true}", async () => {
    fetchImpl = (url) => routeClientError(url) || jsonResp({});
    const res = await send({
      type: "VAULT_MIRROR",
      data: { kind: "comments", pageUrl: "https://x.test/a", items: [{ id: 1 }] },
    });
    assert.deepStrictEqual(res, { success: true });
    assert.deepStrictEqual(storageData.get("kb_vault_v1").pages["https://x.test/a"].comments, [{ id: 1 }]);
  });

  await check("A4b VAULT_MIRROR 存储写失败：返回失败并上报诊断", async () => {
    fetchImpl = (url) => routeClientError(url) || jsonResp({});
    storageFailure = "disk full";
    const res = await send({
      type: "VAULT_MIRROR",
      data: { kind: "comments", pageUrl: "https://x.test/b", items: [{ id: 2 }] },
    });
    assert.deepStrictEqual(res, { success: false });
    assert.strictEqual(storageData.get("kb_vault_v1").pages["https://x.test/b"], undefined);
    const reported = fetchLog.some((f) => f.url.includes("/client-error"));
    assert.ok(reported, "失败应有 /client-error 诊断上报");
  });

  await check("恢复期间及恢复前载入的标签页不能覆盖新镜像", async () => {
    const data = { kind: "comments", pageUrl: "https://x.test/a", items: [{ id: 2 }] };
    storageData.set("kb_backup_pending", { id: "pending" });
    assert.deepStrictEqual(await send({ type: "VAULT_MIRROR", data }), { success: false });
    storageData.delete("kb_backup_pending");
    storageData.set("kb_backup_restore_generation", { id: "done", mode: "merge" });
    assert.deepStrictEqual(await send({ type: "VAULT_MIRROR", data }), { success: false });
    assert.deepStrictEqual(storageData.get("kb_vault_v1").pages["https://x.test/a"].comments, [{ id: 1 }]);
    assert.deepStrictEqual(await send({ type: "VAULT_MIRROR", data: { ...data, generationId: "done" } }), { success: true });
  });

  await check("页面只读取同源同路径的已提交恢复记录", async () => {
    const probed = ["https://x.test/a", "https://x.test/b", "https://another.test/a"];
    storageData.get("kb_vault_v1").pages[probed[1]] = { comments: [{ id: 3 }] };
    storageData.get("kb_vault_v1").pages[probed[2]] = { comments: [{ id: 4 }] };
    const result = await send(
      { type: "BACKUP_RESTORE_PAGE", id: "done", pageUrls: probed },
      { id: "test-extension-id", url: "https://x.test/a?view=article", tab: { id: 1 } },
    );
    assert.deepStrictEqual(Object.keys(result.pages), [probed[0]]);
  });

  await check("备份 API 不经网页代理转发", async () => {
    for (const path of ["/backup/portable/export", "/comments/../backup/portable/prepare", "/%62ackup/portable/commit"]) {
      const result = await send({ type: "API_FETCH", path, options: { method: "POST" } });
      assert.strictEqual(result.__error, "Unsupported API path");
    }
    assert.strictEqual(fetchLog.length, 0);
  });

  await check("只从顶层本机笔记本打开恢复", async () => {
    const extension = { id: "test-extension-id" };
    const event = { type: "OPEN_NOTEBOOK_RESTORE" };
    const listener = listeners.onMessage[0];
    listener(event, { ...extension, frameId: 1, url: "http://localhost:8765/notebook/" }, () => {});
    listener(event, { ...extension, frameId: 0, url: "http://localhost:8766/notebook/" }, () => {});
    listener(event, { ...extension, frameId: 0, url: "http://localhost:8765/topics/" }, () => {});
    assert.deepStrictEqual(createdTabs, []);
    listener(event, { ...extension, frameId: 0, url: "http://localhost:8765/notebook/" }, () => {});
    assert.deepStrictEqual(createdTabs, [{ url: "chrome-extension://test-extension-id/src/backup/index.html#restore" }]);
  });

  console.log(failures === 0 ? "\nAll RPC characterization checks passed." : `\n${failures} check(s) FAILED`);
  process.exit(failures === 0 ? 0 : 1);
})();
