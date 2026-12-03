// Isolated DOM regression fallback: real content script, mocked extension transport.
const fs=require('fs'),path=require('path');
const {chromium}=require('playwright');
const executablePath=process.env.MARGIN_TEST_CHROME;
if (!executablePath) throw new Error('Set MARGIN_TEST_CHROME to the test Chrome executable');
const launch=chromium.launchPersistentContext.bind(chromium);
chromium.launchPersistentContext=async(dir,opts)=>{
 const arg=opts.args.find(a=>a.startsWith('--load-extension='));
 const ext=arg.slice('--load-extension='.length);
 const ctx=await launch(dir,{...opts,executablePath,args:[]});
 const mock=`globalThis.chrome={runtime:{id:'isolated-fixture',getURL:p=>p,onMessage:{addListener(){}},sendMessage:async(m,cb)=>{if(cb)cb({success:true});return {ok:false,status:503,statusText:'offline fixture',bodyText:'null'};}},storage:{local:{get:(k,cb)=>{if(cb)cb({});return Promise.resolve({});},set:()=>Promise.resolve()}}};`;
 const code=fs.readFileSync(path.join(ext,'src/content/marked.min.js'),'utf8')+'\n'+fs.readFileSync(path.join(ext,'src/content/index.js'),'utf8');
 await ctx.addInitScript({content:mock+'\ndocument.addEventListener("DOMContentLoaded",()=>{\n'+code+'\n});'});
 return ctx;
};
