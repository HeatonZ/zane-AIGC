// Isolated smoke: real React UserPortal and drama package, local in-memory API and synthetic media.
// Run on a developer machine with CHROME_BIN pointing to a Chromium binary. No account or GPU.
import { mkdtemp, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import createPackage from "../scene-packages/drama_studio/index.mjs";
import { episodeStoreKey, seriesStoreKey } from "../scene-packages/drama_studio/lib/state.mjs";
import { createMockFramework } from "../scene-packages/drama_studio/test/mock-framework.mjs";
import manifestFile from "../scene-packages/drama_studio/package.json";
const root = resolve(import.meta.dir, ".."), require = createRequire(import.meta.url);
const chrome = [process.env.CHROME_BIN, "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "/usr/bin/chromium", "/usr/bin/google-chrome"].find(p => p && existsSync(p));
if (!chrome) throw Error("Set CHROME_BIN to an installed Chromium browser.");
const spec = manifestFile.zaneScenePackage, id = "drama_studio", title = "灯光回归样例", bible = "蓝衣主角穿过走廊，服装连续。";
const fixture = {
  title, bible, style: "低饱和青光，墙面保持中性。", directorStyle: "冷峻悬疑克制流",
  treatment: "先停半拍，镜头才前移。" + "反光服从表演。".repeat(88),
};
const shots = ["走到灯下", "灯逐渐变亮", "回头查看", "沿走廊离开"];
const tmp = await mkdtemp(join(tmpdir(), "zane-drama-ui-")), reports = Promise.withResolvers(), calls = [], runs = new Map();
const mock = createMockFramework({
  storyboard: ({runId}) => ({ runId, status: "completed", outputs: [
    { key: "storyboard", type: "text", value: shots.join("；") },
    { key: "boards", type: "json", value: shots.map((summary, index) => ({
      sheet_index: index + 1, duration_sec: 5 + index, summary, panel_count: 1,
      panels: [{ visual: summary, shot_type: "中景", dialogue: index === 0 ? "演员：灯亮了。" : "" }],
    })) },
    { key: "images", type: "image_list", value: shots.map((_, index) => "/fixture/board-" + index + ".png") },
  ] }),
  video: ({runId}) => ({ runId, status: "completed", outputs:[{key:"result",type:"video_list",value:["/fixture/clip.mp4"]}] }),
});
const pkg = createPackage(mock.framework);
let browser, server;
// This function executes inside the test page. All requests go to the test loopback server.
async function checkPage({title, bible, style, directorStyle, treatment}) {
  const wait = async find => { const deadline=Date.now()+12000; while(Date.now()<deadline){ const x=find(); if(x)return x; await new Promise(r=>setTimeout(r,40)); } throw Error("未见目标控件: "+find+"；"+(document.querySelector('[role=alert]')?.textContent??"")); };
  const field = key => document.querySelector('[data-field-key="'+key+'"] :is(input,textarea,select)');
  const set = async (key, value) => {
    const el=await wait(()=>field(key));
    const proto={INPUT:HTMLInputElement.prototype,TEXTAREA:HTMLTextAreaElement.prototype,SELECT:HTMLSelectElement.prototype}[el.tagName];
    Object.getOwnPropertyDescriptor(proto,"value").set.call(el,value);
    el.dispatchEvent(new Event(el.tagName==="SELECT"?"change":"input",{bubbles:true}));
    await new Promise(r=>setTimeout(r,35));
  };
  const button = txt => [...document.querySelectorAll("button")].find(b=>b.textContent.trim()===txt&&!b.disabled);
  try {
    await wait(()=>document.querySelector('[data-mtw-stage="series-create"]'));
    await set("series",title); await set("series_bible",bible);
    await set("style",style); await set("director_style",directorStyle); await set("director_treatment",treatment);
    if (!field("idea") || !field("series").labels[0].textContent.includes("剧名")) throw Error("向导创意或可访问剧名标签缺失");
    (await wait(()=>button("创建剧"))).click();
    await wait(()=>document.querySelector('[data-mtw-stage="episode-create"]'));
    (await wait(()=>button("取消"))).click();
    (await wait(()=>button("编辑全局设定"))).click();
    if (field("director_treatment")?.value && field("director_treatment").value.length !== 600) throw Error("预期编辑表单复用 600 字摘要");
    await set("series_bible",bible+"地面不变。");
    (await wait(()=>button("保存全局设定"))).click();
    (await wait(()=>button("新建一集"))).click();
    await set("idea","人物走到走廊尽头的灯下再离开。");
    (await wait(()=>[...document.querySelectorAll("button")].find(b=>/创建.*集|建这一集/.test(b.textContent.trim())&&!b.disabled))).click();
    const storyboard=await wait(()=>document.querySelector('article[data-stage-action="generate_storyboard"]'));
    storyboard.querySelector("button").click();
    await wait(()=>document.body.textContent.includes("分镜拆段」已完成"));
    const segmentCards=()=>[...document.querySelectorAll('[aria-label="本集分段"] .mtw-seg-card-btn')];
    if (segmentCards().length!==4 || storyboard.dataset.done!=="true") throw Error("分镜已完成但未就地刷新四个分段和步骤状态");
    const counts=document.querySelector(".sws-state-meta")?.textContent??"";
    if(!counts.includes("已登记 4 段") || !counts.includes("已出片 0 段")) throw Error("工程账把待拍分段当成已出片："+counts);

    const assembleCard=()=>document.querySelector('article[data-stage-action="assemble_episode"]');
    if(!assembleCard()?.querySelector("button").disabled) throw Error("0/4 无片段时不应放行整集合片");
    for (let index=0; index<4; index++) {
      (await wait(()=>segmentCards()[index]?.disabled===false && segmentCards()[index])).click();
      (await wait(()=>button("出这一段"))).click();
      (await wait(()=>button("确认提交"))).click();
      await wait(()=>document.querySelector('[data-mtw-stage="segment"] .mtw-status-pill.is-completed'));
      (await wait(()=>document.querySelector('.mtw-crumb button:last-of-type:not(:disabled)'))).click();
      const card = await wait(assembleCard), count = (index + 1) + "/4";
      if(!document.querySelector('[data-mtw-stage="episode"] .mtw-status-pill')?.textContent.includes(count)) throw Error("出片后进度未正确变为 "+count);
      if(index<3 && (!card.querySelector("button").disabled || !card.textContent.includes(count))) throw Error(count+" 尚未完成所有段却放行整集合片，或没有显示等待原因");
    }
    const card=await wait(()=>!assembleCard()?.querySelector("button").disabled && assembleCard());
    const check=card.querySelector('input[type=checkbox]'); if(!check?.checked||!check.labels[0].textContent.includes("字幕"))throw Error("合片卡无默认开启且可识别的字幕开关");
    check.click(); await new Promise(r=>setTimeout(r,70)); card.querySelector("button").click();
    await wait(()=>document.body.textContent.includes("整集合片」已完成"));
    await fetch("/report",{method:"POST",body:JSON.stringify({ok:true})});
  } catch(e) { await fetch("/report",{method:"POST",body:JSON.stringify({ok:false, why:String(e), controls:[...document.querySelectorAll("button")].map(b=>b.textContent.trim()).slice(-15)})}); }
}
try {
 const entry=join(tmp,"fixture.mjs");
 await Bun.write(entry, "import React from "+JSON.stringify(require.resolve("react"))+";\nimport {createRoot} from "+JSON.stringify(require.resolve("react-dom/client"))+";\nimport Portal from "+JSON.stringify(join(root,"src/features/UserPortal.tsx"))+";\ncreateRoot(document.querySelector('#root')).render(React.createElement(Portal,{user:{id:'fixture',displayName:'Fixture',role:'user',enabled:true,packageIds:['drama_studio']},entryPackageId:'drama_studio',onLogout(){}}));\n("+checkPage.toString()+")("+JSON.stringify(fixture)+");");
 const build=await Bun.build({entrypoints:[entry],target:"browser",minify:true,env:"disable",define:{'process.env.NODE_ENV':'"production"','__APP_VERSION__':'"fixture"','__WORKBENCH_RELEASE__':'"fixture"'}});
 if(!build.success)throw Error(build.logs.map(String).join("\n")); const js=build.outputs.find(o=>o.path.endsWith(".js"));
 const detail={packageId:id,title:spec.title,version:spec.version,versionId:spec.version,fields:spec.inputs,steps:[],presentation:spec.presentation,inputDefaults:Object.fromEntries(spec.inputs.filter(f=>f.defaultValue!==undefined).map(f=>[f.key,f.defaultValue]))};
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
     calls.push({action,inputs:b.inputValues});const rec={packageRunId:b.packageRunId,packageId:id,status:"completed",title:action,stage:"completed",createdAt:new Date().toISOString()};
     // Current public REST start returns a flat receipt; client recovers by GET on the same ID.
     runs.set(b.packageRunId,rec);return json(rec);}
   if(path.startsWith("/api/v1/self/package-runs/")&&runs.has(path.split("/").at(-1)))return json(runs.get(path.split("/").at(-1)));
   return json({items:[],packageRuns:[],hasMore:false,total:0});
 }});
 browser=spawn(chrome,["--headless=new","--disable-gpu","--no-first-run","--disable-extensions","--disable-sync","--disable-background-networking","--user-data-dir="+join(tmp,"profile"),server.url.href],{stdio:"ignore",windowsHide:true});
 const report=await Promise.race([reports.promise,new Promise((_,rej)=>setTimeout(()=>rej(Error("Browser smoke timed out")),40000).unref())]);
 if(!report.ok)throw Error(JSON.stringify(report));
 const expectedActions=["create_series","update_series","create_episode","generate_storyboard",...Array(4).fill("run_segment"),"assemble_episode"];
 if(calls.map(call=>call.action).join()!==expectedActions.join() || runs.size!==expectedActions.length)throw Error("重复提交或缺失回执");
 if(calls[0]?.inputs.series!==title || calls[0]?.inputs.series_bible!==bible || calls[0]?.inputs.idea!==undefined)throw Error("建剧提交错位");
 const storedSeries=(await mock.framework.store.get(seriesStoreKey(title)))?.value;
 const storedEpisode=(await mock.framework.store.get(episodeStoreKey(title,"1")))?.value;
 if(calls[1].inputs.director_treatment!==undefined || storedSeries?.director_treatment!==fixture.treatment || storedEpisode?.director_treatment!==fixture.treatment)throw Error("编辑其他设定截短或丢失原导演阐述");
 const storyboardInputs=mock.sceneCalls.find(call=>call.scene==="storyboard")?.inputValues;
 if(storyboardInputs?.style!==fixture.style || !storyboardInputs.story.includes(fixture.directorStyle) || !storyboardInputs.story.includes(fixture.treatment))throw Error("分镜覆盖或丢失了本剧导演、画风设定");
 if(calls.at(-1)?.inputs.auto_subtitles!==false || mock.exportPlans.at(-1)?.overlays?.length || mock.exportPlans.at(-1)?.segments?.length!==4)throw Error("合片未尊重无自动字幕");
 console.log("PASS: Chromium create/edit series -> inherit full treatment -> create episode -> storyboard shows four draft cards without refresh -> render all four in order -> unlock assemble without auto subtitles; exactly one receipt per action (synthetic media).");
} finally {browser?.kill();server?.stop(true);await rm(tmp,{recursive:true,force:true,maxRetries:5,retryDelay:350}).catch(()=>{});}
