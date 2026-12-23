#!/usr/bin/env node
// Synthetic fixtures only. Execute the production storage functions, without a browser/profile.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { test } = require('node:test');
const source = fs.readFileSync(require('node:path').join(__dirname, '../src/content/index.js'), 'utf8');
function section(a, b) { return source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a))); }
const code = section('let kbRestoreBlocked', 'console.info(')
  + section('  function _pageUrlWithoutHash', '  let panelEl = null;')
  + section('  function _commentMergeKey', '  function getProblemReportOptions(')
  + section('  async function submitReply(', '  async function submitComment(')
  + section('  function _backendReplyToLocal', '  let _backendPageCommentsHydrated')
  + section('  const HL_KEY', '  // ── 临时高亮')
  + section('  function _surrounding(pos)', '  // ── 划线 ↔ 卡片')
  + section('  let _pendingSyncRetried', '  // ── Capture upsert');
const A = 'https://mp.weixin.qq.com/s?__biz=fixture&mid=111&idx=1&sn=aaa&chksm=one#rd';
const A2 = 'https://mp.weixin.qq.com/s?chksm=two&idx=1&mid=111&__biz=fixture&sn=aaa#rd';
const B = 'https://mp.weixin.qq.com/s?__biz=fixture&mid=222&idx=1&sn=bbb#rd';
function setup(href = A, storage = new Map()) {
  const calls = [];
  const ctx = { URL, view: null, location: new URL(href), document: {title:'Fixture'}, crypto: require('node:crypto').webcrypto,
    localStorage: {get length(){return storage.size;},key:i=>Array.from(storage.keys())[i],getItem:k=>storage.get(k) ?? null,setItem:(k,v)=>storage.set(k,v)},
    chrome:{runtime:{sendMessage(){},lastError:null}}, setTimeout(){}, updateBadge(){},
    kbRandomId:()=>String(Math.random()), console, syncCaptureToVault(){},
    kbApiFetch:async(path,opts)=>{calls.push({path,body:JSON.parse(opts.body)}); return {ok:false};} };
  vm.createContext(ctx); vm.runInContext(code,ctx);
  return {ctx,storage,calls};
}
test('different WeChat articles never share new comments or highlights',()=>{
 const a=setup(); a.ctx.addComment('quote','new A'); a.ctx.saveHighlights([{id:4,excerpt:'highlight A'}]);
 const b=setup(B,a.storage); assert.equal(b.ctx.load().length,0); assert.equal(b.ctx.loadHighlights().length,0);
 assert.notEqual(a.ctx._storageUrl(),b.ctx._storageUrl());
});
test('same WeChat article survives share parameters and reload',()=>{
 const a=setup(); a.ctx.addComment('quote','new A');
 assert.equal(setup(A2,a.storage).ctx.load()[0].text,'new A');
});
test('new writes never overwrite legacy buckets, including replies/highlights/pending state',()=>{
 const a=setup(); const key='kb_comments_https://mp.weixin.qq.com/s';
 const legacy=JSON.stringify([{id:1,text:'old',excerpt:'old quote',replies:[{id:2,text:'old reply'}],aiPending:{startedAt:'2026-01-01'}}]);
 a.storage.set(key,legacy); a.storage.set('kb_highlights_https://mp.weixin.qq.com/s',JSON.stringify([{id:8,excerpt:'old highlight'}]));
 a.ctx.addComment('new quote','new A');
 assert.equal(a.storage.get(key),legacy);
 assert.equal(setup(B,a.storage).ctx.load().length,0);
 assert.equal(a.storage.get(key),legacy);
 assert.equal(setup(A2,a.storage).ctx.load().length,1);
 assert.equal(setup(A2,a.storage).ctx.loadHighlights().length,0);
});
test('old full URL and trailing-slash buckets remain readable',()=>{
 const a=setup();
 for (const [i,k] of a.ctx._pageUrlCandidates().entries()) a.storage.set('kb_comments_'+k,JSON.stringify([{id:100+i,text:k}]));
 const n=a.ctx.load().length; a.ctx.addComment('x','new'); assert.equal(a.ctx.load().length,n+1);
});
test('new record keeps its capture origin',()=>{
 const a=setup(); const c=a.ctx.addComment('q','n'); assert.equal(c.sourceUrl,A); assert.equal(c.pageKey,a.ctx._storageUrl());
});
test('pending sync does not assign source-less legacy comments to the current article',async()=>{
 const a=setup(); a.storage.set('kb_comments_https://mp.weixin.qq.com/s',JSON.stringify([{id:7,text:'legacy',replies:[]}]));
 a.ctx.retryPendingEngineSync(); await Promise.resolve(); assert.equal(a.calls.length,0);
});
test('pending sync retains source URL even if navigation happens during retry',async()=>{
 const a=setup(); a.ctx.addComment('q','n',{type:'range-v2',prefix:'before ',exact:'q',suffix:' after'});
 // Capture the list first, then change location as a real SPA navigation can do.
 const pending=a.ctx.load(); a.ctx.load=()=>pending; a.ctx.location=new URL(B);
 a.ctx.retryPendingEngineSync(); await Promise.resolve(); assert.equal(a.calls[0].body.page_url,A);
 assert.equal(a.calls[0].body.surrounding_text,'before q after');
});
test('query-defined pages and hash routes remain distinct',()=>{
 for(const [a,b] of [['https://example.test/watch?v=1','https://example.test/watch?v=2'],['https://example.test/#/a','https://example.test/#/b'],['https://example.test/p','https://example.test/p/'],['https://mp.weixin.qq.com/s/shortA','https://mp.weixin.qq.com/s/shortB']]) assert.notEqual(setup(a).ctx._storageUrl(),setup(b).ctx._storageUrl());
});
test('incomplete or ambiguous WeChat identity never collapses to /s',()=>{
 for(const u of ['https://mp.weixin.qq.com/s?mid=111','https://mp.weixin.qq.com/s?__biz=x&mid=111&mid=222&idx=1']) assert.notEqual(setup(u).ctx._storageUrl(),'https://mp.weixin.qq.com/s');
});
test('backend hydration cannot discard locally saved replies',()=>{
 const a=setup(); const c=a.ctx.addComment('q','n');
 const comments=a.ctx.load(); comments[0].agentCommentId=77;
 comments[0].replies=[{id:501,text:'local offline followup',isAI:false},{id:502,text:'old AI reply',isAI:true}];a.ctx.save(comments);
 a.ctx._mergeBackendComments([{id:77,page_url:A,comment:'n',replies:[{id:502,content:'old AI reply',author:'agent'}]}]);
 assert(a.ctx.load()[0].replies.some(r=>r.text==='local offline followup'));
});
test('account and article index are part of WeChat identity',()=>{
 const first=setup().ctx._storageUrl();
 for (const u of [A.replace('fixture','other-account'),A.replace('idx=1','idx=2')]) assert.notEqual(first,setup(u).ctx._storageUrl());
});
test('legacy replies added by another old tab remain visible after a v2 write',()=>{
 const a=setup();const k='kb_comments_'+A;
 a.storage.set(k,JSON.stringify([{id:8,text:'legacy',replies:[{text:'first',isAI:false}]}]));
 a.ctx.addComment('q','new');
 a.storage.set(k,JSON.stringify([{id:8,text:'legacy',replies:[{text:'first',isAI:false},{text:'second',isAI:true}]}]));
 assert.equal(a.ctx.load().find(c=>c.id===8).replies.length,2);
});
test('identical reply text with distinct IDs is not discarded',()=>{
 const a=setup();
 assert.equal(a.ctx._mergeReplyHistory([{id:1,text:'again',isAI:false}],[{id:2,text:'again',isAI:false}]).length,2);
});

test('legacy records require an article-specific bucket or explicit matching source',()=>{
 const a=setup(); const key='kb_comments_https://mp.weixin.qq.com/s';
 a.storage.set(key,JSON.stringify([{id:1,text:'unknown'},{id:2,text:'A',sourceUrl:A},{id:3,text:'B',sourceUrl:B}]));
 assert.equal(a.ctx.load().length,1); assert.equal(a.ctx.load()[0].text,'A');
 assert.equal(setup(B,a.storage).ctx.load()[0].text,'B');
 a.storage.set('kb_comments_v2:'+a.ctx._storageUrl(),JSON.stringify([{id:4,text:'copied unknown'}]));
 assert.equal(a.ctx.load().length,1);
});

const filePage = 'file:///fixtures/reading-review.html';

test('local HTML reference links share notes and highlights in both directions', () => {
  const base = setup(filePage);
  const ref = setup(filePage + '#ref-6', base.storage);
  base.ctx.addComment('first quote', 'from the document');
  assert.equal(ref.ctx.load()[0].text, 'from the document');
  const note = ref.ctx.addComment('second quote', 'from the reference');
  ref.ctx.saveHighlights([{...ref.ctx._captureSource(), excerpt:'second quote'}]);
  assert.equal(note.sourceUrl, filePage + '#ref-6');
  assert.equal(note.pageKey, filePage);
  const reopened = setup(filePage, base.storage);
  assert.equal(reopened.ctx.load().length, 2);
  assert.equal(reopened.ctx.loadHighlights()[0].excerpt, 'second quote');
});

test('old local HTML anchor buckets are visible from a fresh visit at another anchor', () => {
  const ref = filePage + '#ref-6';
  const a = setup(filePage + '#intro');
  const old = {id:6, pageKey:ref, sourceUrl:ref, pageIdentityVersion:2, text:'old note',
    replies:[{id:7,text:'old reply'}], aiPending:{startedAt:'2026-01-01'}};
  a.storage.set('kb_comments_v2:' + ref, JSON.stringify([old]));
  a.storage.set('kb_highlights_' + ref, JSON.stringify([{id:8,excerpt:'old highlight'}]));
  for (const suffix of ['#/other', '#!/other', '?edition=2#ref-6', '.bak#ref-6']) {
    const other = filePage + suffix;
    a.storage.set('kb_comments_v2:' + other, JSON.stringify([{...old,id:9,pageKey:other}]));
    assert.notEqual(a.ctx._storageUrl(), setup(other).ctx._storageUrl());
  }
  assert.deepEqual(JSON.parse(JSON.stringify(a.ctx.load())), [old]);
  assert.equal(a.ctx.loadHighlights()[0].excerpt, 'old highlight');
  a.ctx.addComment('new quote','new note');
  assert.equal(setup(ref, a.storage).ctx.load().length, 2);
});

test('an old anchor bucket respects replace restores and an offline capture keeps one thread after sync', () => {
  const a = setup(filePage);
  const ref = filePage + '#ref-6';
  const note = {id:1, clientCaptureId:'fixture-id', sourceUrl:ref, pageKey:ref, pageIdentityVersion:2};
  const marker = JSON.stringify({id:'generation-1',replaceId:'replace-1'});
  a.storage.set('kb_backup_applied_v1:' + filePage, marker);
  a.storage.set('kb_comments_v2:' + ref, JSON.stringify([note]));
  assert.equal(a.ctx.load().length, 0);
  a.storage.set('kb_backup_applied_v1:' + ref, marker);
  assert.equal(a.ctx.load().length, 1);
  a.ctx.save([{...note, agentCommentId:42}]);
  assert.equal(a.ctx.load().length, 1);
  assert.equal(a.ctx.load()[0].agentCommentId, 42);
});


test('submit records the server ID before rerun and keeps repeated turns distinct after reload',async()=>{
 const {ctx,storage}=setup();
 ctx._mergeBackendComments([{id:77,page_url:A,comment:'note',replies:[]}]);
 const input={value:''}, posts=[], reruns=[];
 ctx.document.getElementById=id=>id==='kb-reply-ta-77'?input:null;
 Object.assign(ctx,{
   telemetryEvent(){},telemetryIdentity:async()=>({}),threadTurnCount:()=>1,charBucket:()=>1,
   updateCommentCard(){}, askAI(){reruns.push(ctx.load()[0].replies.at(-1).backendReplyId);},
   kbApiFetch:async(path,opts)=>{
     posts.push([path,opts.method,JSON.parse(opts.body).content]);
     return {ok:true,json:async()=>({reply_id:200+posts.length})};
   },
 });
 for(let i=0;i<2;i++){
   input.value='again';
   await Promise.all([ctx.submitReply(77),ctx.submitReply(77)]);
 }
 assert.deepEqual(posts,Array(2).fill(['/comments/77/reply','POST','again']));
 assert.deepEqual(reruns,[201,202]);
 const reload=setup(A,storage).ctx;
 reload._mergeBackendComments([{id:77,page_url:A,replies:[201,202].map(id=>({id,author:'user',content:'again'}))}]);
 assert.deepEqual(Array.from(reload.load()[0].replies,r=>r.backendReplyId),[201,202]);
});

test('cached and newly hydrated follow-up echoes keep the original turn before its answer',()=>{
 const time=Date.parse('2026-02-01T08:30:00Z');
 const local={id:time,createdAt:new Date(time).toISOString(),isAI:false,text:'more',backendReplyId:null};
 const answer={id:42,backendReplyId:42,isAI:true,text:'answer'};
 const remote={id:41,author:'user',content:'more',created_at:new Date(time+150).toISOString()};
 for(const cached of [false,true]){
   const {ctx}=setup();
   const replies=[{...local},answer];
   if(cached) replies.push(ctx._backendReplyToLocal(remote));
   ctx.save([{id:7,sourceUrl:A,agentCommentId:77,replies}]);
   if(cached) assert.equal(ctx.load()[0].replies.length,2);
   for(let i=0;i<2;i++) ctx._mergeBackendComments([{id:77,page_url:A,replies:[remote]}]);
   const result=ctx.load()[0].replies;
   assert.deepEqual(Array.from(result,r=>r.backendReplyId),[41,42]);
   assert.equal(result[0].id,time);
   assert.equal(ctx._mergeReplyHistory(result,[local]).length,2);
 }
});

test('legacy matching is one-to-one and preserves offline turns outside the send window',()=>{
 const {ctx}=setup(), now=Date.now();
 const user=(id,offset)=>({id,createdAt:new Date(now+offset).toISOString(),isAI:false,text:'same',backendReplyId:id===now?null:id});
 assert.equal(ctx._mergeReplyHistory([user(now,0)],[user(4,100),user(5,200)]).length,2);
 assert.equal(ctx._mergeReplyHistory([user(now,0)],[user(4,60000)]).length,2);
 assert.equal(ctx._mergeReplyHistory([user(now,0)],[{...user(4,100),isAI:true}]).length,2);
});
