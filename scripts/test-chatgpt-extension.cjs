// Exercise the packaged MV3 extension against an isolated engine. Never target production.
const { chromium } = require("playwright");
const fs = require("node:fs"), path = require("node:path"), assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const http = require("node:http");
const root = path.resolve(__dirname, "..");
const dir = process.env.MARGIN_TEST_DIR;
const port = Number(process.env.MARGIN_TEST_PORT);
if (!dir || !(port >= 10000 && port < 65536)) throw Error("Set MARGIN_TEST_DIR and isolated MARGIN_TEST_PORT");
const ext = path.join(dir, "extension");
const mode = process.argv[2];
if (!["mock","prepare","live"].includes(mode)) throw Error("Specify mock, prepare or live");
const api = "http://127.0.0.1:" + port;

async function main() {
  execFileSync("python3", ["scripts/build-store-zip", "--out", dir], {cwd:root});
  const version = require(path.join(root,"manifest.json")).version;
  execFileSync("unzip", ["-oq", path.join(dir, "margin-v"+version+".zip"), "-d",ext]);
  require("./inline-panel-fixture.cjs")(ext);
  for (const file of ["src/background/index.js","src/popup/popup.js","src/notebook/app.js"]) {
    const p = path.join(ext,file);
    fs.writeFileSync(p,fs.readFileSync(p,"utf8").replace(/http:\/\/(localhost|127\.0\.0\.1):8766/g,api));
  }
  const ctx = await chromium.launchPersistentContext("", {channel:"chromium",headless:true,
    args:["--disable-extensions-except="+ext,"--load-extension="+ext]});
  const site = http.createServer((req,res)=>{
    res.setHeader("Content-Type","text/html; charset=utf-8");
    res.end("<title>Reading exercise</title><p>The blue notebook contains exactly seven pages.</p>");
  });
  try {
    const sw = ctx.serviceWorkers()[0] || await ctx.waitForEvent("serviceworker");
    const origin = new URL(sw.url()).protocol+"//"+new URL(sw.url()).host;
    fs.writeFileSync(path.join(dir,"origin"),origin);
    if (mode === "prepare") return;
    let popup = await ctx.newPage();
    popup.setDefaultTimeout(15000);
    await popup.goto(origin+"/src/popup/index.html");
    await popup.locator("#screenA:visible,#screenE:visible,#screenG:visible").first().waitFor();
    // This flow specifically exercises manual invocation and retry.
    await popup.waitForSelector("#autoReplySwitch:enabled");
    assert(await popup.isChecked("#autoReplySwitch"), "New comments request AI replies by default");
    await popup.uncheck("#autoReplySwitch");
    if (await popup.isVisible("#screenE")) await popup.click("#eSwitchBtn");
    if (!(await popup.isVisible("#screenG"))) await popup.click("#aChoosePlan:visible,#fPlan:visible");
    if (mode === "mock") {
      assert.match(await popup.innerText("#planLoginHint"), /OpenAI 官方页面/);
      await popup.route("**/config/chatgpt/login", route => route.fulfill({
        status: 503, json: {detail:"本机引擎缺少 ChatGPT 登录组件。"}
      }), {times:1});
      await popup.click("#planLogin");
      await popup.waitForSelector('#planMessage[role="alert"]:visible');
      assert.match(await popup.innerText("#planMessage"), /缺少 ChatGPT 登录组件/);
      // Exercise chrome.tabs.create, intercepting the official page before any network request.
      await ctx.route("https://auth.openai.com/**", route => route.fulfill({body:"Mock consent"}));
      const opened = ctx.waitForEvent("page",{timeout:15000});
      await popup.click("#planLogin");
      const consent = await opened;
      await consent.waitForLoadState();
      const auth = new URL(consent.url());
      assert.equal(auth.origin,"https://auth.openai.com");
      await popup.waitForSelector("#planCancel:visible");
      assert.equal(await popup.getAttribute("#planMessage","role"),"status");
      await consent.close();
      console.log("PASS visible login failure, retry and actual authorization tab (mock issuer)");
      const q = auth.searchParams;
      const callback = new URL(q.get("redirect_uri"));
      callback.search = new URLSearchParams({code:q.get("nonce"),client_id:"issued",state:"wrong"});
      assert.equal((await ctx.request.get(callback.href)).status(),400);
      callback.searchParams.set("state",q.get("state"));
      // The real toolbar popup closes when the user leaves for the login tab.
      await popup.close();
      const result = await ctx.request.get(callback.href);
      assert.equal(result.status(),200);
      assert.match(await result.text(),/保存并使用 ChatGPT 订阅/);
    }
    async function activate() {
      await popup.waitForSelector("#planSave");
      if (mode === "mock") {
        assert(await popup.isVisible("#planSetup"));
        assert.match(await popup.innerText("#planSetup"),/网页翻译可直接选择/);
        assert(await popup.isHidden("#planWelcome"));
        await popup.selectOption("#planEffort","low");
      }
      await popup.click("#planSave");
      await popup.waitForSelector("#ePlan");
      if (mode === "mock") {
        await popup.waitForSelector("#planWelcome:visible");
        assert.match(await popup.innerText("#planWelcome"),/已启用 ChatGPT 订阅/);
        const dismissed = popup.waitForResponse(r=>r.url().endsWith("/config/chatgpt/welcome") && r.request().method()==="POST");
        await popup.click("#planUnderstood");
        await dismissed;
      }
      const usage = popup.locator("#ePlan a");
      assert(await usage.isVisible());
      assert.equal(await usage.getAttribute("href"),"https://chatgpt.com/settings/usage");
      assert.match(await usage.innerText(),/用量与每周上限/);
    }
    if (mode === "live") await activate();
    await new Promise(resolve=>site.listen(0,"127.0.0.1",resolve));
    const page = await ctx.newPage();
    page.setDefaultTimeout(15000);
    await page.goto("http://127.0.0.1:"+site.address().port+"/article");
    await page.waitForSelector("p");
    if (mode === "mock") {
      await page.hover("#kb-badge");
      await page.click("#kb-dock-translate");
      await page.click('[data-translation-engine="gpt"]');
      await page.waitForSelector("p > [data-margin-translation]:not([data-margin-translation-pending])");
      assert.equal(await page.locator("#kb-comment-panel").count(), 0);
      await page.hover("#kb-badge");
      await page.click("#kb-dock-translate");
      console.log("PASS webpage GPT translation before enabling ChatGPT for comments");
    }
    await page.waitForTimeout(600);
    await page.locator("p").click({clickCount:3});
    await page.click("#kb-bar-comment");
    await page.keyboard.type("How many pages are in this notebook? Answer with the digit only.");
    await page.keyboard.press("Control+Enter");
    await page.waitForSelector("#kb-cp-send-btn", { state: "attached" });
    assert.equal(await page.textContent("#kb-cp-send-btn"), "发送");
    await page.waitForFunction(()=>document.querySelector("#kb-badge .kb-orb-count")?.textContent==="1");
    await page.waitForSelector("#kb-plan-usage",{state:"attached"});
    assert.equal(await page.getAttribute("#kb-plan-usage a","href"),"https://chatgpt.com/settings/usage");
    await page.locator("[data-ask-ai]").evaluate(btn=>btn.click());
    await page.waitForTimeout(150);
    assert(await page.isVisible("[data-ask-ai]"),"synthetic click started a paid request");
    await page.click("[data-ask-ai]");
    const replies = page.locator(".kb-reply.ai .kb-reply-body");
    await replies.first().waitFor({state:"attached",timeout:180000});
    if (mode === "mock") {
      assert.match(await replies.first().innerText(),/保存并使用 ChatGPT 订阅/);
      popup = await ctx.newPage();
      popup.setDefaultTimeout(15000);
      await popup.goto(origin+"/src/popup/index.html");
      await activate();
      await page.click("[data-regenerate-ai]");
      await page.waitForFunction(()=>document.querySelector(".kb-reply.ai .kb-reply-body")?.textContent.trim()==="7",null,{timeout:30000});
      console.log("PASS login without activation, actionable error, reopen, save and regenerate");
    }
    assert.equal((await replies.first().textContent()).trim(),"7");
    assert(await page.isHidden("#kb-plan-usage"),"normal reading should have no usage banner");
    console.log("PASS selected text, saved comment and first answer");
    if (await page.isVisible("[data-jump-ai]")) await page.click("[data-jump-ai]");
    await page.click("[data-open-reply]");
    await page.fill(".kb-inline-reply textarea","Add two to your previous answer. Reply with the digit only.");
    await page.click("[data-send-reply]");
    await replies.nth(1).waitFor({state:"attached",timeout:180000});
    assert.equal((await replies.nth(1).textContent()).trim(),"9");
    await page.reload();
    await page.waitForFunction(()=>Object.values(localStorage).some(v=>v.includes("Add two to your previous answer")));
    await page.waitForSelector("mark.kb-comment-highlight",{state:"attached"});
    const notebook = await ctx.newPage();
    await notebook.goto(origin+"/src/notebook/index.html");
    await notebook.waitForSelector("#kb-nb-plan");
    assert(await notebook.isDisabled("#kb-nb-thinking-refresh"));
    const storage = await sw.evaluate(()=>chrome.storage.local.get(null));
    assert(!/fixture-secret|access_token|refresh_token|code_verifier/.test(JSON.stringify(storage)));
    console.log("PASS follow-up, reload and extension storage check");
    if (mode === "mock") {
      // The original popup closed during login. Re-enable on an already open article.
      await popup.waitForSelector("#autoReplySwitch:enabled");
      assert.equal(await popup.isChecked("#autoReplySwitch"), false);
      await page.bringToFront();
      await page.click("#kb-badge");
      await page.waitForSelector("#kb-cp-body");
      await page.locator("p").first().click({clickCount:3});
      await page.click("#kb-bar-comment");
      await page.keyboard.type("For a new note, double the number of pages.");
      await page.mouse.click(10, 400);
      await page.waitForSelector("#kb-cp-textarea");
      await popup.check("#autoReplySwitch");
      await page.waitForFunction(()=>document.querySelector("#kb-cp-send-btn")?.textContent==="发送并请 AI 回复");
      await page.evaluate(()=>{
        document.querySelector("#kb-cp-send-btn").click();
        document.querySelector("#kb-cp-textarea").dispatchEvent(new KeyboardEvent("keydown",{ctrlKey:true,key:"Enter"}));
      });
      assert.match(await page.inputValue("#kb-cp-textarea"), /double the number/);
      await page.press("#kb-cp-textarea","Control+Enter");
      const card = page.locator(".kb-cmt-card").filter({hasText:"double the number"});
      await card.locator(".kb-cmt-actions").getByText("AI 思考中").waitFor();
      assert.equal(await card.locator("[data-ask-ai]").count(), 0);
      await card.locator(".kb-reply.ai .kb-reply-body").waitFor({state:"attached",timeout:30000});
      assert.equal((await card.locator(".kb-reply.ai .kb-reply-body").textContent()).trim(),"14");
      console.log("PASS saved preference, live toggle, trusted shortcut and automatic reply");
      await popup.click("#ePlanSettings");
      await popup.waitForSelector("#planSave");
      assert(await popup.isHidden("#planWelcome"));
      await popup.click("#planLogout");
      await popup.waitForFunction(()=>document.querySelector("#planAccount").textContent==="未登录");
      console.log("PASS logout");
    }
  } finally { site.close(); await ctx.close(); }
}
main().catch(e=>{ console.error(mode==="mock"?e.message:e.message.split("Call log:")[0]); process.exitCode=1; });
