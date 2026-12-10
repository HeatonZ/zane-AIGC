// Integration driver only; no HTTP responses are mocked or fulfilled here.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import {spawn} from "node:child_process";
const [origin,profile,exe]=process.argv.slice(2), base=new URL(origin);
assert.equal(base.hostname,"127.0.0.1");assert.equal(base.protocol,"http:");assert.equal(base.origin,origin);
assert.ok(!Object.keys(process.env).some(k=>/^(?:PG|ZANE_(?:QWEN_|ADMIN_|SOURCE_SMOKE_))|^PYTHONPATH$/i.test(k)));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function until(read,ms){const end=Date.now()+ms;do{const v=await read();if(v)return v;await sleep(45);}while(Date.now()<end);throw Error("timed out");}
const edge=spawn(exe,["--headless=new","--remote-debugging-port=0","--remote-debugging-address=127.0.0.1","--user-data-dir="+profile,"--no-first-run","--no-default-browser-check","--no-proxy-server","--disable-component-update","--disable-background-networking","--disable-sync","--disable-extensions","--disable-domain-reliability","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1","about:blank"],{windowsHide:true,stdio:"ignore"});
const closed=new Promise(r=>{edge.once("close",r);edge.once("error",r);});
let ws,cmd,answer;
try{
  const port=await until(async()=>{if(edge.exitCode!==null)throw Error("Edge ended");try{return Number((await fs.readFile(path.join(profile,"DevToolsActivePort"),"utf8")).split(/\r?\n/)[0]);}catch{}},12500);
  const tabs=await(await fetch("http://127.0.0.1:"+port+"/json/list")).json();
  const tab=tabs.find(v=>v.type==="page"&&v.url==="about:blank");assert.ok(tab);
  ws=new WebSocket(tab.webSocketDebuggerUrl);await new Promise((r,j)=>{ws.addEventListener("open",r,{once:true});ws.addEventListener("error",j,{once:true});});
  const pending=new Map(),wire=[],faults=[],blocked=[];let index=0,sockets=0;
  cmd=(method,params={},timeout=4500)=>new Promise((resolve,reject)=>{const id=++index,t=setTimeout(()=>{pending.delete(id);reject(Error("CDP "+method));},timeout);
    pending.set(id,v=>{clearTimeout(t);v.error?reject(Error("CDP failed")):resolve(v.result);});ws.send(JSON.stringify({id,method,params}));});
  ws.addEventListener("message",e=>{const a=JSON.parse(e.data);if(a.id){const f=pending.get(a.id);if(f){pending.delete(a.id);f(a);}return;}
    if(a.method==="Network.webSocketCreated")sockets++;
    if(a.method==="Runtime.exceptionThrown")faults.push("uncaught");
    if(a.method==="Network.responseReceived"&&a.params.response.url.startsWith(origin+"/"))wire.push([new URL(a.params.response.url).pathname,a.params.response.status]);
    if(a.method==="Fetch.requestPaused"){const q=a.params, dest=new URL(q.request.url);if(dest.origin!==origin||q.request.method!=="GET"){
      blocked.push(dest.origin===origin?"method":"other-origin");void cmd("Fetch.failRequest",{requestId:q.requestId,errorReason:"BlockedByClient"}).catch(()=>{});
    }else{void cmd("Fetch.continueRequest",{requestId:q.requestId}).catch(()=>{});}}});
  const value=async expression=>{const a=await cmd("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true});assert.ok(!a.exceptionDetails,"browser evaluation failed");return a.result.value;};
  await cmd("Network.enable");await cmd("Page.enable");await cmd("Runtime.enable");
  await cmd("Network.setCacheDisabled",{cacheDisabled:true});await cmd("Fetch.enable",{patterns:[{urlPattern:"*"}]});
  await cmd("Page.navigate",{url:origin+"/app"});
  // No auth/status implementation exists in this private slice. Keep its real 404 and disabled login.
  const view=await until(()=>value("(()=>{const f=document.querySelector('#root form.cdk-gate');const a=f?.querySelector('[role=alert]');const sheet=[...document.styleSheets].map(s=>s.href).find(s=>s&&new URL(s).pathname.startsWith('/assets/'));return f&&f.querySelector('h1')?.innerText==='登录'&&f.querySelector('button')?.disabled===true&&a?.textContent.includes('404')&&sheet?{title:document.title,view:'login-disabled-unmigrated-auth',ink:getComputedStyle(document.documentElement).getPropertyValue('--ink').trim(),stylesheet:new URL(sheet).pathname}:null})()"),9000);
  assert.equal(view.ink,"#20251f");
  const api=await value("(async()=>{const r=await fetch('/api/v1/settings/qwen-tts',{headers:{Authorization:'Bearer fixture-admin'},cache:'no-store'});return {status:r.status,body:await r.text(),cacheControl:r.headers.get('cache-control'),etag:r.headers.get('etag'),requestId:r.headers.get('x-request-id')};})()");
  assert.equal(api.status,200);assert.equal(api.cacheControl,"no-store");assert.ok(api.etag&&api.requestId);
  const data=JSON.parse(api.body);assert.equal(data.format,"zane-studio.qwen-tts/v1");
  assert.equal(wire.filter(x=>x[0]==="/api/v1/settings/qwen-tts"&&x[1]===200).length,1);
  assert.ok(wire.some(x=>x[0]==="/api/auth/status"&&x[1]===404));
  assert.ok(wire.some(x=>x[0].endsWith(".js")&&x[1]===200)&&wire.some(x=>x[0]===view.stylesheet&&x[1]===200));
  assert.equal(sockets,0);assert.equal(faults.length,0);assert.ok(blocked.every(s=>s==="other-origin"));
  answer={api,view,edgeUA:await value("navigator.userAgent"),loadedJs:wire.filter(x=>x[0].endsWith(".js")&&x[1]===200).length,unmigratedAuth:404,successfulQwenGets:1,blockedOutsideOrigin:blocked.length,devWebSockets:sockets,edgePid:edge.pid,edgePort:port};
}finally{
  try{if(cmd)await cmd("Browser.close",{},850);}catch{}try{ws?.close();}catch{}
  await Promise.race([closed,sleep(1500)]);
  if(edge.exitCode===null&&edge.signalCode===null){
    if(process.platform==="win32"){const t=spawn("taskkill",["/T","/F","/PID",String(edge.pid)],{windowsHide:true,stdio:"ignore"});await new Promise(r=>{t.once("close",r);t.once("error",r);});}
    else edge.kill("SIGTERM");
  }
  await Promise.race([closed,sleep(1500)]);assert.ok(edge.exitCode!==null||edge.signalCode,"Edge still running");
}
console.log(JSON.stringify(answer));
