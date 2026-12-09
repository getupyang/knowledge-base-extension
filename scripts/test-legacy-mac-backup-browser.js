#!/usr/bin/env node
// Run on macOS with Playwright, native Chrome and the Python backend dependencies installed.
// Use the release tag as the source extension. All browser, engine and fixture data is disposable.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawn, execFileSync } = require("node:child_process");
const { once } = require("node:events");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "..");
const A = "https://margin-roundtrip.example/note", B = "https://margin-roundtrip.example/highlight";
const when = "2026-01-01T00:00:00.000Z";
const note = { id: 41, agentCommentId: 37, clientCaptureId: "synthetic-thread-37", excerpt: "Old question quote", text: "Old question", createdAt: when,
  replies: [{id: 51, backendReplyId: 91, text: "Reply to the old question", isAI: true, createdAt: when}] };
const mark = { id: 42, excerpt: "Never mirrored quote", createdAt: when, position: {
  startXPath: "/html/body/article/p[1]/text()[1]", endXPath: "/html/body/article/p[1]/text()[1]",
  startOffset: 0, endOffset: "Never mirrored quote".length } };
const mirror = {version: 1, pages: {[A]: {title: "Synthetic A", comments: [note], highlights: []}}};
const python = process.env.MARGIN_TEST_PYTHON || "python3";
const chrome = process.env.MARGIN_TEST_CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const sleep = ms => new Promise(ok => setTimeout(ok, ms));
const zip = (file, member) => JSON.parse(execFileSync("unzip", ["-p", file, member], {encoding:"utf8"}));
const run = (bin, args, options={}) => execFileSync(bin,args,{cwd:root,...options});
const contexts = new Set(), processes = new Set();
const userSite = run(python, ["-c", "import site; print(site.getusersitepackages())"], {encoding:"utf8"}).trim();
async function engine(home) {
  const portProbe = net.createServer();
  portProbe.listen(0, "127.0.0.1");
  await once(portProbe, "listening");
  const port = portProbe.address().port;
  await new Promise(resolve => portProbe.close(resolve));
  const data = path.join(home,"engine");
  fs.mkdirSync(data, {recursive:true});
  const env = {HOME:home, PATH:process.env.PATH, LANG:"en_US.UTF-8", PYTHONPATH:userSite, PYTHONDONTWRITEBYTECODE:"1",
    MEMAI_CONFIG_FILE:path.join(home,"config"), KB_DATA_DIR:data, KB_DISABLE_LEGACY_DB_MIGRATION:"1",
    MARGIN_CLOUD_ENDPOINT:"disabled", MARGIN_INGEST_TOKEN:"disabled", MEMAI_REQUIRE_TOKEN:"on",
    MEMAI_NOTION_BACKUP_ENABLED:"0", http_proxy:"http://127.0.0.1:9", https_proxy:"http://127.0.0.1:9"};
  const p = spawn(python, ["-m","uvicorn","agent_api:app","--host","127.0.0.1","--port",String(port)],
    {cwd:path.join(root,"backend"),env,stdio:["ignore","pipe","pipe"]});
  processes.add(p);
  let log = "";
  p.stderr.on("data", s => {log=(log+s).slice(-1500);}); p.stdout.resume();
  const base = "http://127.0.0.1:"+port;
  for (let attempt=0; attempt<125; attempt++) {
    if (p.exitCode !== null) break;
    if (await fetch(base+"/health").then(r=>r.ok,()=>false)) return {base,port,db:path.join(data,"comments.db")};
    await sleep(100);
  }
  throw Error("Isolated engine did not start. "+log);
}
async function openChrome(home, port) {
  const ctx = await chromium.launchPersistentContext(path.join(home, "Library/Application Support/Google/Chrome"), {
    executablePath:chrome,headless:true,ignoreDefaultArgs:["--disable-extensions"],
    args:["--enable-unsafe-extension-debugging","--disable-background-networking","--proxy-server=http://127.0.0.1:9",
      "--proxy-bypass-list=<-loopback>;127.0.0.1:"+port+";localhost:"+port]});
  contexts.add(ctx);
  await ctx.route("https://margin-roundtrip.example/**", r=>r.fulfill({contentType:"text/html",
    body:"<!doctype html><title>Synthetic</title><article><p>"+(r.request().url()===B?mark.excerpt:note.excerpt)+"</p></article>"}));
  return ctx;
}
async function close(ctx) { await ctx.close(); contexts.delete(ctx); }
async function load(ctx, ext) {
  const cdp = await ctx.browser().newBrowserCDPSession();
  const {id} = await cdp.send("Extensions.loadUnpacked",{path:ext});
  await cdp.detach();
  return "chrome-extension://"+id;
}
async function extensionPage(ctx,origin,sub) {const p=await ctx.newPage(); await p.goto(origin+"/src/"+sub+"/index.html"); return p;}
async function waitUi(p,selector,status) {
  try {
    await p.waitForFunction(([sel,s])=>!document.querySelector(sel).hidden || document.querySelector(s).dataset.kind==="error",[selector,status],{timeout:25000});
    assert.equal(await p.locator(selector).isVisible(),true,await p.locator(status).innerText());
  } catch (e) {throw Error(String(e)+"; "+await p.locator(status).innerText());}
}
async function main() {
  assert.equal(process.platform,"darwin");
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(),"margin-legacy-e2e-"));
  try {
    const before = path.join(tmp,"old-home"), after=path.join(tmp,"new-home"), ext=path.join(tmp,"margin"), pkg=path.join(tmp,"release");
    fs.mkdirSync(ext); fs.mkdirSync(pkg);
    // No previous personal backup, browser profile or database is read. Rebuild both releases from source.
    const tar=run("git",["archive","v0.4.1","manifest.json","assets","src"],{maxBuffer:32*1024*1024});
    run("tar",["-x","-C",ext],{input:tar});
    assert.equal(JSON.parse(fs.readFileSync(path.join(ext,"manifest.json"))).version,"0.4.1");
    const src=await engine(before);
    run(python,["-c",[
      "import sqlite3,sys",
      "db=sqlite3.connect(sys.argv[1])",
      "db.execute('INSERT INTO comments(id,page_url,page_title,client_capture_id,selected_text,comment,created_at,updated_at) VALUES(37,?,?,?,?,?,?,?)',sys.argv[2:])",
      "db.execute('INSERT INTO replies(id,comment_id,author,content,created_at) VALUES(91,37,?,?,?)',('agent','Reply to the old question',sys.argv[-1]))",
      "db.commit()",
    ].join("\n"),src.db,A,"Synthetic A",note.clientCaptureId,note.excerpt,note.text,when,when]);
    const old=await openChrome(before,src.port);
    // Enter an old website record before loading Margin and close its tab so it cannot be mirrored.
    const originPage=await old.newPage(); await originPage.goto(B);
    await originPage.evaluate(row=>localStorage.setItem("kb_highlights_"+location.href,JSON.stringify([row])),mark);
    await originPage.close();
    const oldOrigin=await load(old,ext);
    const initial=await extensionPage(old,oldOrigin,"popup");
    await initial.evaluate(v=>chrome.storage.local.set({kb_vault_v1:v}),mirror);
    assert.deepEqual(await initial.evaluate(async()=>Object.keys((await chrome.storage.local.get("kb_vault_v1")).kb_vault_v1.pages)),[A]);
    await close(old);
    for(const name of ["manifest.json","assets","src","scripts/build-store-zip","scripts/update-unpacked-extension"]) {
      const dst=path.join(pkg,name);fs.mkdirSync(path.dirname(dst),{recursive:true});fs.cpSync(path.join(root,name),dst,{recursive:true});
    }
    run(python,["scripts/build-store-zip"],{cwd:pkg});
    const version=JSON.parse(fs.readFileSync(path.join(pkg,"manifest.json"))).version;
    const release=path.join(pkg,"dist","margin-v"+version+".zip");
    // Use the shipped updater on the existing folder, as the interactive installer does.
    // Keep a harmless old file to exercise the local selection receipt with a non-pristine folder.
    fs.writeFileSync(path.join(ext,"old-install-note.txt"),"Synthetic old installation metadata.");
    const update = (args) => run(python,["scripts/update-unpacked-extension",...args,ext],
      {cwd:pkg,env:{HOME:before,PATH:process.env.PATH,LANG:"en_US.UTF-8",PYTHONDONTWRITEBYTECODE:"1"}});
    update(["--check"]);update([]);
    const receipt = path.join(before,".knowledge-base-extension","trusted-unpacked-margin.json");
    assert.deepEqual(JSON.parse(fs.readFileSync(receipt)),{directory:fs.realpathSync(ext),version});
    assert.equal(fs.statSync(receipt).mode & 0o777,0o600);
    assert.ok(fs.existsSync(path.join(ext,"old-install-note.txt")));
    // Install the unchanged release archive into the second, clean environment.
    const freshExt=path.join(tmp,"installed-new");fs.mkdirSync(freshExt);run("unzip",["-q",release,"-d",freshExt]);
    const upgraded=await openChrome(before,src.port), origin=await load(upgraded,ext);
    assert.equal(origin,oldOrigin,"Upgrade must retain the old extension id");
    const up=await extensionPage(upgraded,origin,"popup");
    await up.evaluate(base=>chrome.storage.local.set({kb_api_base_override:base}),src.base);
    const [out]=await Promise.all([upgraded.waitForEvent("page"),up.getByRole("link",{name:"备份与恢复"}).click()]);
    await out.locator("#include-legacy").waitFor({state:"visible"});
    assert.equal(await out.locator("#include-legacy").isChecked(),true);
    assert.deepEqual(await out.evaluate(async()=>Object.keys((await chrome.storage.local.get("kb_vault_v1")).kb_vault_v1.pages)),[A]);
    await out.locator("#preview-export").click();await waitUi(out,"#export-preview","#export-status");
    assert.match(await out.locator("#export-scope").innerText(),/已核对.*Chrome/);
    const [dl]=await Promise.all([out.waitForEvent("download",{timeout:25000}),out.locator("#download-backup").click()]);
    const archive=path.join(tmp,"synthetic.marginbackup");await dl.saveAs(archive);
    assert.equal(zip(archive,"manifest.json").browser_scope,"verified_profile");
    const v=zip(archive,"browser.json");
    assert.equal(v.pages[B].highlights[0].excerpt,mark.excerpt);
    assert.equal(v.pages[A].comments[0].replies[0].text,note.replies[0].text);
    assert.deepEqual(await out.evaluate(async()=>Object.keys((await chrome.storage.local.get("kb_vault_v1")).kb_vault_v1.pages)),[A]);
    assert.deepEqual(await out.evaluate(()=>chrome.storage.local.get("kb_portable_export_proof")),{});
    await close(upgraded);
    console.log("PASS native Chrome 0.4.1 upgrade: default UI preview verified the profile; UI download contains the never-mirrored anchor and original thread");
    const dst=await engine(after), fresh=await openChrome(after,dst.port), newOrigin=await load(fresh,freshExt);
    const start=await extensionPage(fresh,newOrigin,"popup");
    await start.evaluate(base=>chrome.storage.local.set({kb_api_base_override:base}),dst.base);
    const notebook=await extensionPage(fresh,newOrigin,"notebook");
    const [input]=await Promise.all([fresh.waitForEvent("page"),notebook.getByRole("button",{name:"从备份恢复"}).click()]);
    const [chooser]=await Promise.all([input.waitForEvent("filechooser"),input.locator("#choose-file").click()]);
    await chooser.setFiles(archive);await waitUi(input,"#restore-preview","#restore-status");
    assert.equal(await input.locator("#merge-mode").isChecked(),true);
    await input.locator("#apply-restore").click();await waitUi(input,"#open-notebook","#restore-status");
    const b=await fresh.newPage();await b.goto(B);
    await b.locator("mark.kb-comment-highlight").filter({hasText:mark.excerpt}).waitFor();
    assert.equal(await b.locator("mark.kb-comment-highlight").count(),1);
    const a=await fresh.newPage();await a.goto(A);await a.locator("#kb-badge").click();
    const card=a.locator(".kb-cmt-card").filter({hasText:note.text});
    await card.waitFor();assert.match(await card.innerText(),/Reply to the old question/);
    assert.equal(await a.locator(".kb-cmt-card").count(),1);
    const row=run(python,["-c","import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute('SELECT c.comment,r.content FROM comments c JOIN replies r ON c.id=r.comment_id').fetchall())",dst.db],{encoding:"utf8"});
    assert.match(row,/Old question.*Reply to the old question/);
    await close(fresh);
    console.log("PASS empty notebook file chooser -> merge -> independent anchor visible on page B; original reply visible under page A's restored question; database relationship preserved");
  } finally {
    for(const ctx of contexts) await ctx.close().catch(()=>{});
    await Promise.all([...processes].map(async p=>{if(p.exitCode!==null || p.signalCode!==null)return; const stopped=once(p,"exit");p.kill("SIGTERM");await stopped;}));
    fs.rmSync(tmp,{recursive:true,force:true});
  }
}
main().catch(e=>{console.error(e.message || e);process.exitCode=1;});
