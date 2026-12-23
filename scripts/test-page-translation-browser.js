#!/usr/bin/env node
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const url = "https://code.claude.com/docs/en/how-claude-code-works";
const xUrl = "https://x.com/example/status/123";
const xShell = '<!doctype html><html lang="ja"><body><main><h1>Post</h1></main></body></html>';
const xReader = `<article data-testid="twitterArticleReadView">
  <div data-testid="twitter-article-title"><div>Article title</div></div>
  <div data-testid="twitterArticleRichTextView" lang="en">
    <div data-testid="longformRichTextComponent" contenteditable="false">
      <div data-block="true"><div class="public-DraftStyleDefault-block">
        <span>Article prose</span><br><a href="#example">with a link.</a>
      </div></div>
      <div data-block="true"><h2>Article section</h2></div>
      <div data-block="true" contenteditable="true">Draft editor text</div>
      <div style="height:3000px"></div>
      <div id="article-end" data-block="true"><div>Final paragraph</div></div>
    </div>
  </div>
</article>`;
const live = process.env.MARGIN_TRANSLATION_LIVE === "1";
const snapshot = process.env.MARGIN_TRANSLATION_HTML;
const stableChrome = process.env.MARGIN_TRANSLATION_CHROME === "1";
const fixture = `<!doctype html><html lang="en"><head><title>Documentation</title></head><body>
  <nav><p>Navigation controls</p></nav>
  <main><h1>How sessions work</h1>
    <p id="lead">Run <code>/resume</code> to <a href="#sessions">reopen a session</a>.</p>
    <ul><li id="outer">An outer item<ul><li>Another item</li></ul></li></ul>
    <table><tr><th>Environment</th><td>Local machine</td></tr></table>
    <pre><code>claude --continue</code></pre>
    <aside><p>Table of contents</p></aside>
    <p hidden>Hidden content</p>
    <p id="failure">Simulated failed paragraph</p>
    <p>已经是中文。</p>
    <p lang="fr">Un paragraphe en français.</p>
    <div style="height:3000px"></div><p id="skipped">Skip past this paragraph.</p>
    <div style="height:3000px"></div><p id="deferred">Translate this paragraph after scrolling.</p>
  </main>
  <iframe title="Subframe" src="/test-subframe"></iframe>
</body></html>`;

async function mockEngine(batches, firstBatch) {
  const server = http.createServer(async (request, response) => {
    if (request.url !== "/translate/page") {
      response.writeHead(404).end();
      return;
    }
    let body = "";
    for await (const chunk of request) body += chunk;
    const { blocks } = JSON.parse(body);
    batches.push(blocks);
    response.writeHead(200, { "Content-Type": "application/x-ndjson" });
    response.write(JSON.stringify({ index: 0, text: "译文 " + blocks[0] }) + "\n");
    const finish = () => {
      for (const [index, text] of blocks.entries()) {
        if (index) response.write(JSON.stringify({ index, text: "译文 " + text }) + "\n");
      }
      response.end('{"done":true}\n');
    };
    if (batches.length === 1) firstBatch.release = finish;
    else finish();
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  return server;
}

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "margin-page-translation-"));
  const extension = path.join(tmp, "extension");
  fs.mkdirSync(extension);
  for (const file of ["manifest.json", "src", "assets"]) {
    fs.cpSync(path.join(root, file), path.join(extension, file), { recursive: true });
  }
  if (!live) {
    const script = path.join(extension, "src/content/page-translation.js");
    fs.writeFileSync(script, `
      const Translator = {
        async create({ signal, monitor }) {
          if (!navigator.userActivation.isActive) throw Error("Missing user activation");
          const target = new EventTarget();
          monitor(target);
          target.dispatchEvent(Object.assign(new Event("downloadprogress"), { loaded: 0.4 }));
          await new Promise((resolve, reject) => {
            document.addEventListener("margin-test-model-ready", resolve, { once: true, signal });
            signal.addEventListener("abort", () => reject(signal.reason), { once: true });
          });
          signal.throwIfAborted();
          return {
            async translate(text) {
              await new Promise(resolve => setTimeout(resolve, 20));
              signal.throwIfAborted();
              if (text.includes("Simulated failed")) throw Error("Simulated failed paragraph");
              if (text.includes("⟦")) return "译文，已丢失占位符";
              return "译文 " + text;
            },
            destroy() {},
          };
        },
      };
    ` + fs.readFileSync(script, "utf8"));
  }
  let context;
  let server;
  const batches = [];
  const firstBatch = {};
  try {
    if (!live && !snapshot) {
      server = await mockEngine(batches, firstBatch);
      const background = path.join(extension, "src/background/index.js");
      fs.writeFileSync(background, fs.readFileSync(background, "utf8")
        .replaceAll("http://localhost:8766", `http://127.0.0.1:${server.address().port}`));
    }
    context = await chromium.launchPersistentContext(path.join(tmp, "profile"), {
      channel: stableChrome ? "chrome" : "chromium",
      headless: true,
      viewport: { width: 1440, height: 960 },
      ignoreDefaultArgs: [
        ...(live ? ["--disable-component-update", "--disable-background-networking"] : []),
        ...(stableChrome ? ["--disable-extensions"] : []),
      ],
      args: stableChrome ? ["--enable-unsafe-extension-debugging"]
        : [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`],
    });
    if (stableChrome) {
      const cdp = await context.browser().newBrowserCDPSession();
      await cdp.send("Extensions.loadUnpacked", { path: extension });
      await cdp.detach();
    }
    await context.route("http://localhost:8766/**", route => route.abort());
    if (snapshot) {
      await context.route(url, route => route.fulfill({
        contentType: "text/html",
        body: fs.readFileSync(snapshot, "utf8").replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, ""),
      }));
    } else if (!live) {
      await context.route("https://code.claude.com/**", route => route.fulfill({
        contentType: "text/html",
        body: route.request().url() === url ? fixture : "<p>Child document content</p>",
      }));
    }
    const page = await context.newPage();
    await page.goto(url, { waitUntil: "commit" });
    const badge = page.locator("#kb-badge");
    await badge.waitFor();
    assert.equal(await badge.textContent().then(text => text.trim()), "");
    assert.equal(await badge.evaluate(button => getComputedStyle(button).borderRadius), "50%");
    await page.waitForFunction(() => document.querySelector(".kb-orb-mark")?.naturalWidth === 128);
    assert.match(await badge.locator("img").getAttribute("src"), /\/assets\/icons\/icon128\.png$/);
    assert.deepEqual(await badge.locator("img").evaluate(image => {
      const scale = new DOMMatrixReadOnly(getComputedStyle(image).transform);
      return [scale.a, scale.d];
    }), [0.9, 0.9]);
    if (!live && !snapshot) {
      const before = await badge.boundingBox();
      assert.equal(before.width, 36);
      assert.equal(await page.evaluate(() => document.documentElement.clientWidth) - before.x - before.width, 7);
      await page.mouse.move(before.x + before.width / 2, before.y + before.height / 2);
      await page.mouse.down();
      await page.mouse.move(130, 126, { steps: 8 });
      await page.mouse.up();
      const after = await badge.boundingBox();
      assert(Math.abs(after.x - 112) < 2 && Math.abs(after.y - 108) < 2);
      assert.equal(await page.locator("#kb-comment-panel").count(), 0);
      await page.mouse.move(10, 10);
      // Late hydration can discard extension nodes after the first paint.
      const originalBadge = await badge.elementHandle();
      await page.evaluate(() => {
        document.querySelector("#kb-page-tools").remove();
        document.querySelector("#kb-comment-style").remove();
      });
      await badge.waitFor({ timeout: 3000 });
      assert.equal(await originalBadge.evaluate(el => el === document.querySelector("#kb-badge")), true);
      assert.deepEqual(await badge.boundingBox(), after);
      await page.evaluate(() => {
        const body = document.createElement("body");
        body.append(document.querySelector("main"));
        document.body.replaceWith(body);
      });
      await badge.waitFor({ timeout: 3000 });
      assert.equal(await badge.count(), 1);
      await badge.hover();
      await page.locator("#kb-dock-translate").click();
      await page.locator("#kb-translation-picker").waitFor({ timeout: 3000 });
      console.log("✓ Dock survives late page rendering and body replacement without reload");
      await page.reload();
      await page.waitForSelector("#kb-page-tools[data-positioned][data-open-right]");
      const restored = await badge.boundingBox();
      assert(Math.abs(after.x - restored.x) < 2 && Math.abs(after.y - restored.y) < 2);
    }
    const original = await page.locator("h1").first().textContent();
    const toggle = page.locator("#kb-dock-translate");
    assert(!await toggle.isVisible());
    await badge.hover();
    await toggle.waitFor();
    if (!live && !snapshot) assert((await toggle.boundingBox()).x > (await badge.boundingBox()).x + 36);
    assert.equal(await page.locator("#kb-comment-panel").count(), 0);
    const translations = page.locator("[data-margin-translation]:not([data-margin-translation-pending])");
    const placeholders = page.locator("[data-margin-translation-pending]");
    if (!live && !snapshot) {
      assert.equal(await page.frameLocator("iframe").locator("#kb-badge").count(), 0);
      await toggle.evaluate(button => button.click());
      assert.equal(await toggle.textContent(), "翻译");
    }
    await toggle.click();
    const picker = page.locator("#kb-translation-picker");
    assert.equal(await picker.locator("[data-translation-engine]").count(), 2);
    await picker.locator('[data-translation-engine="free"]').click();
    assert.equal(await page.locator("#kb-comment-panel").count(), 0);
    if (live) {
      console.log("Claude Code HTML loaded, waiting for Chrome Translator API");
      try {
        await page.waitForFunction(() =>
          document.querySelector("[data-margin-translation]:not([data-margin-translation-pending])") ||
          document.querySelector("#kb-dock-translate")?.textContent === "翻译",
        undefined, { timeout: 70000 });
      } catch (error) {
        const status = await page.locator("#kb-translation-status").textContent();
        throw new Error(`Browser translation timed out: ${status}`, { cause: error });
      }
      assert(await translations.count(), await page.locator("#kb-translation-status").textContent());
      assert.equal(await page.locator("h1").first().textContent(), original);
      console.log("✓ Native Chrome translation inserted on the Claude Code sample");
      return;
    }

    await placeholders.first().waitFor();
    assert.equal(await placeholders.first().evaluate(element => getComputedStyle(element).display), "inline-block");
    assert.match(await page.locator("#kb-toast").textContent(), /首次使用.*40%/);
    await page.evaluate(() => document.dispatchEvent(new Event("margin-test-model-ready")));
    await page.waitForFunction(() => document.querySelector("#kb-dock-translate")?.textContent === "隐藏译文");
    await placeholders.first().waitFor({ state: "detached" });
    await page.locator("#kb-toast").waitFor({ state: "detached" });
    if (snapshot) {
      assert(await page.locator("#page-title > [data-margin-translation]").count());
      assert(await page.locator('#content :is(p,[data-as="p"]) > [data-margin-translation]').count());
      const firstCell = page.locator("#content td").first();
      assert.equal(await firstCell.locator("[data-margin-translation]").count(), 0);
      await firstCell.evaluate(cell => cell.scrollIntoView({ block: "center", behavior: "instant" }));
      await firstCell.locator("[data-margin-translation]:not([data-margin-translation-pending])").waitFor();
      assert.equal(await page.locator("nav,pre,#table-of-contents").locator("[data-margin-translation]").count(), 0);
      assert.equal(await page.locator("#page-title").textContent(), original);
      console.log(`✓ Claude Code HTML layout: ${await translations.count()} blocks, including heading, prose and table cells`);
      return;
    }
    assert.equal(await translations.count(), 6);
    assert.equal(await page.locator("#kb-translation-status").textContent(), "1 处正文未能翻译。");
    assert.equal(await page.locator("h1").textContent(), original);
    assert.equal(await page.locator("#lead a").getAttribute("href"), "#sessions");
    assert.equal(await page.locator("#lead code").textContent(), "/resume");
    assert.equal(await page.locator("#outer > [data-margin-translation] + ul").count(), 1);
    assert.equal(await page.locator("nav,aside,pre,[hidden]").locator("[data-margin-translation]").count(), 0);

    const session = await context.newCDPSession(page);
    const { root: documentNode } = await session.send("DOM.getDocument", { depth: -1, pierce: true });
    function textNodes(node) {
      return [node.nodeValue, ...(node.children || []).flatMap(textNodes), ...(node.shadowRoots || []).flatMap(textNodes)];
    }
    assert(textNodes(documentNode).includes("译文 Run /resume 译文 to reopen a session."));
    assert(!(await page.locator("main").innerText()).includes("译文"));
    await badge.hover();
    await toggle.click();
    assert.equal(await translations.count(), 0);

    await toggle.click();
    await page.getByLabel("记住此选择").check();
    await picker.locator('[data-translation-engine="gpt"]').click();
    await page.locator("h1").locator("[data-margin-translation]:not([data-margin-translation-pending])").waitFor();
    assert.equal(await translations.count(), 1);
    firstBatch.release();
    await placeholders.first().waitFor({ state: "detached" });
    assert.equal(batches.length, 1);
    assert(!batches.flat().some(text => /Skip past|after scrolling/.test(text)));
    await page.locator("#deferred").evaluate(element => element.scrollIntoView({ block: "center" }));
    await page.locator("#deferred").locator("[data-margin-translation]:not([data-margin-translation-pending])").waitFor();
    assert(batches.flat().includes("Translate this paragraph after scrolling."));
    assert(!batches.flat().includes("Skip past this paragraph."));

    await page.reload();
    await page.evaluate(() => scrollTo(0, 0));
    await badge.hover();
    await toggle.click();
    await page.locator("h1").locator("[data-margin-translation]:not([data-margin-translation-pending])").waitFor();
    assert(!await picker.isVisible());
    await badge.hover();
    await page.getByRole("button", { name: "切换翻译方式" }).click();
    assert(await picker.isVisible());
    assert(await page.getByLabel("记住此选择").isChecked());
    await page.getByLabel("记住此选择").uncheck();
    await picker.locator('[data-translation-engine="free"]').click();
    await page.waitForFunction(() => document.querySelector("#kb-dock-translate").textContent === "取消翻译");
    await page.evaluate(() => history.pushState({}, "", "/docs/en/another-page"));
    await page.waitForFunction(() => document.querySelector("#kb-dock-translate").textContent === "翻译");
    assert.equal(await translations.count(), 0);
    assert.equal(await placeholders.count(), 0);
    assert.equal(await page.locator("#kb-toast").count(), 0);
    console.log("✓ Trusted choice, saved GPT preference, progressive delivery, viewport-only batches, switching and navigation");

    await context.route("https://x.com/example/status/*", route =>
      route.fulfill({ contentType: "text/html", body: xShell }));
    await page.goto(xUrl);
    await badge.hover();
    await toggle.click();
    const batchStart = batches.length;
    await picker.locator('[data-translation-engine="gpt"]').click();
    assert.equal(await page.locator("#kb-translation-status").textContent(), "正在识别当前可见正文…");
    await page.evaluate(html => document.body.insertAdjacentHTML("beforeend", html), xReader);
    await page.locator('[data-testid="twitter-article-title"] > [data-margin-translation]').waitFor();
    await page.locator("h2 > [data-margin-translation]:not([data-margin-translation-pending])").waitFor();
    assert.equal(await translations.count(), 3);
    assert.deepEqual(batches.slice(batchStart).flat(), ["Article title", "Article prose with a link.", "Article section"]);
    assert.equal(await page.getByText("with a link.").getAttribute("href"), "#example");
    await page.locator("#article-end").evaluate(element => element.scrollIntoView({ block: "center" }));
    await page.locator("#article-end > [data-margin-translation]:not([data-margin-translation-pending])").waitFor();
    assert(batches.slice(batchStart).flat().includes("Final paragraph"));

    await page.goto(xUrl + "4");
    await page.locator("main").evaluate(main => {
      main.insertAdjacentHTML("beforeend", `<article data-testid="tweet">
        <div data-testid="tweetText" lang="en"><span>An English post.</span></div>
        <button>Open actions</button>
      </article><article data-testid="tweet">
        <div data-testid="tweetText" lang="fr">Un message en français.</div>
      </article>`);
    });
    await badge.hover();
    await toggle.click();
    const postStart = batches.length;
    await picker.locator('[data-translation-engine="gpt"]').click();
    await page.locator('[data-testid="tweetText"] > [data-margin-translation]:not([data-margin-translation-pending])').waitFor();
    assert.deepEqual(batches.slice(postStart).flat(), ["An English post."]);
    console.log("✓ X Article and post text, delayed mount, viewport batching, links and language filtering");
  } finally {
    if (context) await context.close();
    if (server) await new Promise(resolve => server.close(resolve));
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
