const {chromium}=require('playwright');
const fs=require('fs'),path=require('path'),assert=require('assert/strict');
const root=path.resolve(__dirname,'..');
(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.MARGIN_TEST_CHROME?{executablePath:process.env.MARGIN_TEST_CHROME}:{})});
 try {
 const page=await browser.newPage({viewport:{width:420,height:800}});
 await page.setContent(fs.readFileSync(path.join(root,'src/popup/index.html'),'utf8').replace(/<script[\s\S]*?<\/script>/g,''));
 const source=fs.readFileSync(path.join(root,'src/popup/popup.js'),'utf8');
 await page.addScriptTag({content:`const $=id=>document.getElementById(id); const setText=(id,t)=>$(id).textContent=t; const setStatus=t=>window.statusText=t;let runtimeState={ai:{selectedProvider:'codex_cli',codexEffortChoice:'medium'}};let fail=false;let calls=[];async function api(p,o){calls.push(JSON.parse(o.body));if(fail)throw Error('offline');return {ok:true,ai:{selectedProvider:'codex_cli',codexEffortChoice:JSON.parse(o.body).codexEffort}};}\n`+source.slice(source.indexOf('const MODEL_CHOICE_LABEL'),source.indexOf('function setupE()'))+`\nwindow.testState={render:renderModelBlock,save:saveModelSetting,get:()=>runtimeState.ai,calls,fail:v=>fail=v};document.getElementById('screenE').hidden=false;renderModelBlock(runtimeState.ai);`});
 assert.equal(await page.locator('#modelChoiceLabel').innerText(),'中（默认）');
 assert(await page.locator('#claudeModelChoices').isHidden());
 await page.evaluate(()=>{document.getElementById('modelPanel').hidden=false;});
 await page.screenshot({path:'/private/tmp/margin-codex-effort-popup.png'});
 await page.evaluate(()=>testState.save('codex_cli','codexEffort','low'));
 assert.equal(await page.locator('#modelChoiceLabel').innerText(),'低');
 assert.deepEqual(await page.evaluate(()=>testState.calls[0]),{provider:'codex_cli',codexEffort:'low'});
 await page.evaluate(()=>{testState.fail(true);return testState.save('codex_cli','codexEffort','high');});
 assert.equal(await page.locator('#modelChoiceLabel').innerText(),'低');
 assert((await page.evaluate(()=>statusText)).includes('保存失败'));
 await page.evaluate(()=>testState.render({selectedProvider:'codex_cli'}));assert(await page.locator('#modelConfigBtn').isDisabled());
 await page.evaluate(()=>testState.render({selectedProvider:'codex_cli',codexEffortChoice:'invalid'}));assert(!(await page.locator('#modelConfigBtn').isDisabled()));
 await page.evaluate(()=>testState.render({selectedProvider:'claude_code',claudeModelChoice:'opus'}));
 assert.equal(await page.locator('#modelChoiceLabel').innerText(),'最强');assert(await page.locator('#codexEffortChoices').isHidden());
 await page.evaluate(()=>testState.render({selectedProvider:'api'}));assert(await page.locator('#modelBlockWrap').isHidden());
 console.log('PASS Codex default/save/failure/old-engine, Claude and API UI isolation');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
