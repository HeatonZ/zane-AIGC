// Isolated smoke: real React UserPortal and drama package, local in-memory API and synthetic media.
// Run on a developer machine with CHROME_BIN pointing to a Chromium binary. No account or GPU.
import { mkdtemp, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import createPackage from "../scene-packages/drama_studio/index.mjs";
import { createMockFramework } from "../scene-packages/drama_studio/test/mock-framework.mjs";
import manifestFile from "../scene-packages/drama_studio/package.json";
const root = resolve(import.meta.dir, ".."), require = createRequire(import.meta.url);
const chrome = [process.env.CHROME_BIN, "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "/usr/bin/chromium", "/usr/bin/google-chrome"].find(p => p && existsSync(p));
if (!chrome) throw Error("Set CHROME_BIN to an installed Chromium browser.");
const spec = manifestFile.zaneScenePackage, id = "drama_studio", title = "灯光回归样例", bible = "蓝衣主角穿过走廊，服装连续。";
const tmp = await mkdtemp(join(tmpdir(), "zane-drama-ui-")), reports = Promise.withResolvers(), calls = [], runs = new Map();
const mock = createMockFramework({video: ({runId}) => ({ runId, status:"completed",
  outputs:[{key:"result",type:"video_list",value:["/fixture/clip.mp4"]}] })});
const pkg = createPackage(mock.framework);
let browser, server;
// This function executes inside the test page. All requests go to the test loopback server.
async function checkPage() {
  const wait = async find => { const deadline=Date.now()+12000; while(Date.now()<deadline){ const x=find(); if(x)return x; await new Promise(r=>setTimeout(r,40)); } throw Error("未见目标控件: "+find+"；"+(document.querySelector('[role=alert]')?.textContent??"")); };
  const field = key => document.querySelector('[data-field-key="'+key+'"] :is(input,textarea)');
  const set = async (key, value) => {
    const el=await wait(()=>field(key)); const proto=el.tagName==="TEXTAREA"?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,"value").set.call(el,value); el.dispatchEvent(new Event("input",{bubbles:true}));
    await new Promise(r=>setTimeout(r,35));
  };
  const button = txt => [...document.querySelectorAll("button")].find(b=>b.textContent.trim()===txt&&!b.disabled);
  try {
    await wait(()=>document.querySelector('[data-mtw-stage="series-create"]'));
    await set("series","灯光回归样例"); await set("series_bible","蓝衣主角穿过走廊，服装连续。");
    if (!field("idea") || !field("series").labels[0].textContent.includes("剧名")) throw Error("向导创意或可访问剧名标签缺失");
    (await wait(()=>button("创建剧"))).click();
    await wait(()=>document.querySelector('[data-mtw-stage="episode-create"]') || (field("episode_no") && !field("series")));
    (await wait(()=>[...document.querySelectorAll("button")].find(b=>/创建.*集|建这一集/.test(b.textContent.trim())&&!b.disabled))).click();
    const card=await wait(()=>document.querySelector('article[data-stage-action="assemble_episode"]'));
    const check=card.querySelector('input[type=checkbox]'); if(!check?.checked||!check.labels[0].textContent.includes("字幕"))throw Error("合片卡无默认开启且可识别的字幕开关");
    check.click(); await new Promise(r=>setTimeout(r,70)); card.querySelector("button").click();
    await wait(()=>document.body.textContent.includes("整集合片」已完成"));
    await fetch("/report",{method:"POST",body:JSON.stringify({ok:true})});
  } catch(e) { await fetch("/report",{method:"POST",body:JSON.stringify({ok:false, why:String(e), controls:[...document.querySelectorAll("button")].map(b=>b.textContent.trim()).slice(-15)})}); }
}
try {
 const entry=join(tmp,"fixture.mjs");
 await Bun.write(entry, "import React from "+JSON.stringify(require.resolve("react"))+";\nimport {createRoot} from "+JSON.stringify(require.resolve("react-dom/client"))+";\nimport Portal from "+JSON.stringify(join(root,"src/features/UserPortal.tsx"))+";\ncreateRoot(document.querySelector('#root')).render(React.createElement(Portal,{user:{id:'fixture',displayName:'Fixture',role:'user',enabled:true,packageIds:['drama_studio']},entryPackageId:'drama_studio',onLogout(){}}));\n("+checkPage.toString()+")();");
 const build=await Bun.build({entrypoints:[entry],target:"browser",minify:true,env:"disable",define:{'process.env.NODE_ENV':'"production"','__APP_VERSION__':'"fixture"','__WORKBENCH_RELEASE__':'"fixture"'}});
 if(!build.success)throw Error(build.logs.map(String).join("\n")); const js=build.outputs.find(o=>o.path.endsWith(".js"));
 const detail={packageId:id,title:spec.title,version:spec.version,fields:spec.inputs,steps:[],presentation:spec.presentation,inputDefaults:Object.fromEntries(spec.inputs.filter(f=>f.defaultValue!==undefined).map(f=>[f.key,f.defaultValue]))};
 const json=v=>Response.json(v); const base="/api/v1/self/packages/"+id;
 server=Bun.serve({hostname:"127.0.0.1",port:0,async fetch(req){const path=new URL(req.url).pathname;
   if(path==="/")return new Response("<!doctype html><meta charset=utf-8><div id=root></div><script type=module src='/fixture.js'></script>",{headers:{"content-type":"text/html"}});
   if(path==="/fixture.js")return new Response(js,{headers:{"content-type":"application/javascript"}});
   if(path==="/report"){reports.resolve(await req.json());return json({ok:true});}
   if(path===base)return json(detail);
   if(path===base+"/state")return json(await mock.framework.store.get("episode-state")??{key:"episode-state",revision:0,value:{series:{},episodes:{}}});
   if(path.endsWith("/prepare"))return json({costPlan:{total:0}});
   if(path==="/api/v1/self/credits")return json({balance:0,reserved:0,available:0,unlimited:true});
   if(path===base+"/runs"&&req.method==="POST"){const b=await req.json(),action=b.action??b.inputValues?.action;
     await pkg.run({action,inputs:b.inputValues,runId:b.packageRunId});
     if(action==="create_episode")await pkg.run({action:"run_segment",inputs:{series:title,episode_no:"1",segment:"s01",brief:"灯光变亮",dialogue:"女孩：是谁？"},runId:"synthetic"});
     calls.push({action,inputs:b.inputValues});const rec={packageRunId:b.packageRunId,packageId:id,status:"completed",title:action,stage:"completed",createdAt:new Date().toISOString()};
     // Current public REST start returns a flat receipt; client recovers by GET on the same ID.
     runs.set(b.packageRunId,rec);return json(rec);}
   if(path.startsWith("/api/v1/self/package-runs/")&&runs.has(path.split("/").at(-1)))return json(runs.get(path.split("/").at(-1)));
   return json({items:[],packageRuns:[],hasMore:false,total:0});
 }});
 browser=spawn(chrome,["--headless=new","--disable-gpu","--no-first-run","--disable-extensions","--disable-sync","--disable-background-networking","--user-data-dir="+join(tmp,"profile"),server.url.href],{stdio:"ignore",windowsHide:true});
 const report=await Promise.race([reports.promise,new Promise((_,rej)=>setTimeout(()=>rej(Error("Browser smoke timed out")),40000).unref())]);
 if(!report.ok)throw Error(JSON.stringify(report));
 if(calls.length!==3 || runs.size!==3)throw Error("重复提交或缺失回执");
 if(calls[0]?.inputs.series!==title || calls[0]?.inputs.series_bible!==bible || calls[0]?.inputs.idea!==undefined)throw Error("建剧提交错位");
 if(calls.at(-1)?.inputs.auto_subtitles!==false || mock.exportPlans.at(-1)?.overlays?.length)throw Error("合片未尊重无自动字幕");
 console.log("PASS: Chromium ordinary-user empty library -> visible labelled series+bible -> create series -> create episode -> uncheck subtitles -> assemble; actual package excluded inferred subtitles (synthetic media, no production API).");
} finally {browser?.kill();server?.stop(true);await rm(tmp,{recursive:true,force:true,maxRetries:5,retryDelay:350}).catch(()=>{});}
