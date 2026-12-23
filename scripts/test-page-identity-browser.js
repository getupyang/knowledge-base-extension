#!/usr/bin/env node
// Real extension + synthetic routed pages, isolated profile, offline engine. No user data/LLM.
const { chromium } = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert/strict');
const ROOT = path.resolve(__dirname, '..');
const A = 'https://mp.weixin.qq.com/s?__biz=fixture&mid=111&idx=1&sn=aaa&chksm=one#rd';
const A2 = 'https://mp.weixin.qq.com/s?chksm=two&idx=1&mid=111&__biz=fixture&sn=aaa#rd';
const B = 'https://mp.weixin.qq.com/s?__biz=fixture&mid=222&idx=1&sn=bbb#rd';
const legacyKey = 'kb_comments_https://mp.weixin.qq.com/s';
const old = JSON.stringify([{id:101,excerpt:'Legacy quote',text:'Legacy note',sourceUrl:A,createdAt:'2026-01-01',replies:[{id:102,text:'Legacy reply with `inline`\n\n```text\n<sample>hello</sample>\n```',isAI:true}]}]);
const oldHighlights = JSON.stringify([{id:103,sourceUrl:A,excerpt:'Legacy highlight',position:{startXPath:'/html/body/article/p[2]/text()[1]',startOffset:0,endXPath:'/html/body/article/p[2]/text()[1]',endOffset:16}}]);
async function main(){
 const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'margin-identity-e2e-'));
 const ext=path.join(tmp,'extension'); fs.mkdirSync(ext);
 for(const p of ['manifest.json','src','assets']) fs.cpSync(path.join(ROOT,p),path.join(ext,p),{recursive:true});
  require("./inline-panel-fixture.cjs")(ext);
 const bg=path.join(ext,'src/background/index.js'); fs.writeFileSync(bg,fs.readFileSync(bg,'utf8').replaceAll('http://localhost:8766','http://127.0.0.1:9'));
 const content=path.join(ext,'src/content/index.js'); fs.writeFileSync(content,fs.readFileSync(content,'utf8').replace('    "http://127.0.0.1:8765",','    "http://127.0.0.1:8765",\n    "https://mp.weixin.qq.com",'));
 let ctx;
 try {
  ctx=await chromium.launchPersistentContext(path.join(tmp,'profile'),{channel:'chromium',headless:process.env.MARGIN_TEST_HEADED!=='1',viewport:{width:1280,height:900},args:[`--disable-extensions-except=${ext}`,`--load-extension=${ext}`]});
  await ctx.route('https://mp.weixin.qq.com/**',r=>r.fulfill({contentType:'text/html',body:'<!doctype html><html><head><title>Synthetic article</title><style>pre{background:#111;color:#eee}code{color:#222}pre code{color:inherit}</style></head><body><article><p>Legacy quote</p><p>Legacy highlight</p><p>New article quote</p></article></body></html>'}));
  const page=await ctx.newPage();
  const errors=[];page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(({legacyKey,old,oldHighlights})=>{
   if(!localStorage.getItem('identity-fixture-seeded')){
    localStorage.setItem(legacyKey,old);
    localStorage.setItem('kb_highlights_https://mp.weixin.qq.com/s',oldHighlights);
    localStorage.setItem('identity-fixture-seeded','1');
   }
  },{legacyKey,old,oldHighlights});
  const open=async()=>{
   await page.waitForSelector('#kb-badge'); await page.click('#kb-badge');
   await page.waitForSelector('#kb-comment-panel:not(.kb-btn-hidden)');
  };
  await page.goto(A); await open(); console.log('A legacy panel opened');
  assert(await page.locator('#kb-comment-panel').innerText().then(t=>t.includes('Legacy note')&&t.includes('Legacy reply')));
  assert(await page.locator('mark.kb-comment-highlight').count()>=2);
  for(const colorScheme of ['light','dark']){
   await page.emulateMedia({colorScheme});
   const contrast=await page.locator('#kb-cmt-101 .kb-reply-body code').evaluateAll(nodes=>{
    // Convert the actual computed colors (including OKLCH) to sRGB.
    const ctx=document.createElement('canvas').getContext('2d');
    function luminance(color){
      ctx.fillStyle=color;
      ctx.fillRect(0,0,1,1);
      const [r,g,b]=Array.from(ctx.getImageData(0,0,1,1).data,v=>v/255)
        .map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4);
      return 0.2126*r+0.7152*g+0.0722*b;
    }
    return nodes.map(node=>{
      const fg=luminance(getComputedStyle(node).webkitTextFillColor);
      const bg=luminance(getComputedStyle(node.closest('pre')||node).backgroundColor);
      return (Math.max(fg,bg)+0.05)/(Math.min(fg,bg)+0.05);
    });
   });
   assert.equal(contrast.length,2);
   assert(contrast.every(ratio=>ratio>=4.5),colorScheme+' code contrast '+contrast);
   console.log('✓ '+colorScheme+' inline/block contrast '+contrast.map(x=>x.toFixed(1)));
  }
  await page.emulateMedia({colorScheme:'light'});
  // Click a restored card: its quote is still anchored, not just present in storage.
  await page.locator('#kb-cmt-101 .kb-cmt-quote').click();
  await page.waitForSelector('mark.kb-mark-pulse');console.log('legacy anchor checked');
  await page.evaluate(()=>window.postMessage({__kb_test:'open_comment',excerpt:'New article quote',url:location.href,title:document.title},'*'));
  await page.waitForFunction(()=>document.querySelector('#kb-cp-quote-preview')?.textContent.includes('New article quote'));
  await page.locator('#kb-cp-textarea').fill('New A only');
  await page.locator('#kb-cp-send-btn').click();
  await page.waitForFunction(()=>Object.keys(localStorage).some(k=>k.startsWith('kb_comments_v2:')&&localStorage.getItem(k).includes('New A only')));
  const newRecord=await page.evaluate(()=>JSON.parse(localStorage.getItem(Object.keys(localStorage).find(k=>k.startsWith('kb_comments_v2:')))).find(c=>c.text==='New A only'));
  assert.equal(newRecord.sourceUrl,A);
  console.log('new A stored');await page.goto(B);
  await page.evaluate(()=>window.postMessage({__kb_test:'open_comment',excerpt:'New article quote',url:location.href,title:document.title},'*'));
  await page.waitForSelector('#kb-comment-panel:not(.kb-btn-hidden)');
  let text=await page.locator('#kb-comment-panel').innerText();
  assert(!text.includes('Legacy note'));  assert(!text.includes('New A only'));
  assert(!(await page.locator('mark.kb-comment-highlight').allTextContents()).includes('New article quote'));
  console.log('✓ B excludes all notes and highlights belonging to A');
  await page.goto(A2); await open();
  text=await page.locator('#kb-comment-panel').innerText();
  assert(text.includes('New A only')&&text.includes('Legacy note')&&text.includes('Legacy reply'));
  await page.reload(); await open();
  assert((await page.locator('#kb-comment-panel').innerText()).includes('New A only'));
  assert(await page.locator('mark.kb-comment-highlight').count()>=3);
  const preserved=await page.evaluate(k=>({comments:localStorage.getItem(k),highlights:localStorage.getItem('kb_highlights_https://mp.weixin.qq.com/s')}),legacyKey);
  assert.equal(preserved.comments,old);assert.equal(preserved.highlights,oldHighlights);
  console.log('✓ share variant + reload retains old/new notes, replies and highlight anchors; legacy bytes unchanged');
  const file = path.join(tmp, 'reading-review.html');
  fs.writeFileSync(file, '<!doctype html><title>Local review</title><a href="#ref-6">Reference 6</a><p id="ref-6">Local reference quote</p>');
  const fileUrl = require('node:url').pathToFileURL(file).href;
  // Enable the same file-URL permission a user grants in chrome://extensions.
  const extensionsPage = await ctx.newPage();
  const worker = ctx.serviceWorkers()[0] || await ctx.waitForEvent('serviceworker');
  await extensionsPage.goto('chrome://extensions');
  await extensionsPage.evaluate(id => chrome.developerPrivate.updateExtensionConfiguration({
    extensionId: id, fileAccess: true,
  }), new URL(worker.url()).hostname);
  await extensionsPage.close();
  await page.goto(fileUrl);
  await page.locator('#kb-comment-style').waitFor({state:'attached'});
  await page.getByRole('link', {name:'Reference 6'}).click();
  assert.equal(page.url(), fileUrl + '#ref-6');
  await page.locator('#ref-6').evaluate(element => {
    const range = document.createRange();
    range.selectNodeContents(element);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    element.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
  });
  await page.click('#kb-bar-comment');
  await page.keyboard.type('Local reference note');
  await page.keyboard.press('Control+Enter');
  await page.locator('.kb-cmt-card').getByText('Local reference note').waitFor();
  await page.goto(fileUrl);
  await page.reload();
  await open();
  assert.equal(await page.locator('.kb-cmt-card').getByText('Local reference note').count(), 1);
  assert((await page.locator('mark.kb-comment-highlight').allTextContents()).includes('Local reference quote'));
  console.log('✓ local file anchor note and highlight survive returning to the document and reloading');
  // Short headers may also occur earlier in the article. Drag over actual
  // glyphs so Chromium supplies the same text-node offsets as a reader.
  const tableFile=path.join(tmp,'short-headers.html');
  fs.writeFileSync(tableFile,`<!doctype html><meta charset="utf-8">
    <style>th{padding:12px;font-size:24px}</style>
    <p>先前提到的类别与值</p><span id="blank">&nbsp;</span>
    <table><thead><tr><th>类别</th><th>数值</th></tr></thead></table>`);
  await page.goto(require('node:url').pathToFileURL(tableFile).href);
  await page.locator('#kb-comment-style').waitFor({state:'attached'});
  async function dragHeader(index,start,expected){
   const header=page.locator('th').nth(index);
   const {left,right,y}=await header.evaluate((th,[start,length])=>{
    const range=document.createRange();
    range.setStart(th.firstChild,start);
    range.setEnd(th.firstChild,start+length);
    const r=range.getBoundingClientRect();
    return {left:r.left+2,right:r.right-2,y:r.top+r.height/2};
   },[start,expected.length]);
   await page.mouse.move(left,y);
   await page.mouse.down();
   await page.mouse.move(right,y,{steps:8});
   await page.mouse.up();
   assert.equal(await page.evaluate(()=>window.getSelection().toString().trim()),expected);
   await page.locator('#kb-bar-highlight').waitFor({timeout:2000});
   assert(await page.locator('#kb-bar-comment').isVisible());
  }
  await page.locator('#blank').evaluate(el=>{
   window.getSelection().selectAllChildren(el);
   el.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));
  });
  // The selection bar checks the selection 200 ms after mouseup.
  await page.waitForTimeout(300);
  assert.equal(await page.locator('#kb-sel-bar').count(),0);
  await dragHeader(1,1,'值');
  await page.click('#kb-bar-highlight');
  assert.equal(await page.locator('th mark').textContent(),'值');
  await dragHeader(0,0,'类别');
  await page.click('#kb-bar-comment');
  await page.keyboard.type('Short header note');
  await page.keyboard.press('Control+Enter');
  await page.locator('.kb-cmt-card').filter({hasText:'Short header note'}).locator('.kb-cmt-quote').filter({hasText:'类别'}).waitFor();
  await page.locator('.kb-cmt-card').getByText('Short header note').waitFor();
  await page.reload();
  await page.locator('#kb-badge').waitFor();
  assert.deepEqual(await page.locator('th mark.kb-comment-highlight').allTextContents(),['类别','值']);
  assert.equal(await page.locator('p mark.kb-comment-highlight').count(),0);
  await open();
  assert.equal(await page.locator('.kb-cmt-card').getByText('Short header note').count(),1);
  console.log('✓ one- and two-character header selections support highlighting, commenting and reload');
  assert.deepEqual(errors,[]);
 } finally {if(ctx) await ctx.close();fs.rmSync(tmp,{recursive:true,force:true});}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
