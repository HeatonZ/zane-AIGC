const KEY="story-video-projects";
const safe=(v,l,max=80)=>{const s=String(v??"").trim();if(!s||s.length>max||/[\\/\x00-\x1f:*?"<>|]/.test(s)||s.includes(".."))throw Error(`${l}为空或含非法字符`);return s;};
const xml=s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&apos;");
function timing(raw){const d=typeof raw==="string"?JSON.parse(raw):raw, a=Array.isArray(d)?d:d?.segments??d?.words;if(!Array.isArray(a)||!a.length)throw Error("实际时间戳须为非空数组或含 segments/words 的 JSON");return a.map((x,i)=>{const start=Number(x.start??x.start_time),end=Number(x.end??x.end_time),text=String(x.text??x.word??"").trim();if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end<=start||!text)throw Error(`时间戳第${i+1}项无效`);return{start,end,text};}).sort((x,y)=>x.start-y.start);}
function time(n){const z=Math.round(n*1000),h=Math.floor(z/3600000),m=Math.floor(z%3600000/60000),s=Math.floor(z%60000/1000),ms=z%1000;return`${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")},${String(ms).padStart(3,"0")}`;}
const fileUrl = name => encodeURIComponent(name);
function xmlTimeline(title,imgs,audio,cues,duration,fps){const f=n=>Math.round(n*fps),assets=imgs.map((x,i)=>`<asset id="i${i}" name="${xml(x.name)}" src="${xml(fileUrl(x.path))}" start="0s" duration="${f(x.duration)}/${fps}s" hasVideo="1" hasAudio="0"/>`).join("")+ (audio?`<asset id="aud" name="旁白" src="${xml(fileUrl(audio))}" start="0s" duration="${f(duration)}/${fps}s" hasVideo="0" hasAudio="1"/>`:"");let pos=0;const clips=imgs.map((x,i)=>{const at=pos;pos+=f(x.duration);return`<asset-clip name="${xml(x.name)}" ref="i${i}" offset="${at}/${fps}s" start="0s" duration="${f(x.duration)}/${fps}s"/>`;}).join("");const subs="";return`<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE fcpxml><fcpxml version="1.10"><resources><format id="fmt" name="FFVideoFormat1080p${fps}" frameDuration="1/${fps}s" width="1920" height="1080"/>${assets}</resources><library><event name="故事视频"><project name="${xml(title)}"><sequence format="fmt" duration="${f(duration)}/${fps}s" tcStart="0s" tcFormat="NDF"><spine>${clips}${audio?`<asset-clip name="旁白" ref="aud" role="dialogue" offset="0s" start="0s" duration="${f(duration)}/${fps}s"/>`:""}</spine></sequence></project></event></library></fcpxml>`;}
// 场景出片统一走工作台场景：文生图=moss_image、图生图=image_to_image、配乐=music。包只声明键，不直连 ComfyUI。
const mediasOf=(out,type)=>((out?.outputs??[]).filter(x=>x?.type===type).flatMap(x=>Array.isArray(x.value)?x.value:[x.value]).filter(Boolean));
async function sceneRun(fw,{key,vals,title,log,runId,expectType}){
 if(!fw.scenes.list().some(s=>s.key===key))throw Error(`场景包未声明场景键 ${key}；当前可用：${fw.scenes.list().map(s=>s.key).join("、")}`);
 const started=await fw.scenes.run({scene:key,inputValues:vals,title});
 if(!started?.runId)throw Error("工作台场景没有返回运行 ID");
 log("info","已通过工作台场景提交",{sceneKey:key,sceneId:started.sceneId,sceneRunId:started.runId,packageRunId:runId});
 if(started.status!=="completed")throw Error(`场景未完成：${started.error||started.status}`);
 const media=mediasOf(started,expectType);
 if(!media.length)throw Error(`完成状态但没有 ${expectType} 输出`);
 return{sceneRunId:started.runId,sceneId:started.sceneId,versionId:started.versionId,media};
}
export default function createPackage(fw){
 async function read(){const d=await fw.store.get(KEY);return{doc:d,state:d?.value&&typeof d.value==="object"?structuredClone(d.value):{projects:{}}};}
 async function update(fn,log){for(let i=0;i<3;i++){const{doc,state}=await read(),r=fn(state);try{await fw.store.set(KEY,state,{expectedRevision:doc?.revision??0});return r;}catch(e){if(!/CONFLICT|409|已被修改/.test(`${e?.code??""} ${e?.message??e}`)||i===2)throw e;log?.("warn","工程账冲突，重读重试",{attempt:i+1});}}}
 async function run({inputs={},log=fw.log,runId}={}){const action=String(inputs.action??""),project=safe(inputs.project,"项目名");if(action==="create_project")return{outputs:await update(s=>{if(s.projects[project])return{action,project,alreadyExists:true};s.projects[project]={project,createdAt:new Date().toISOString(),story:"",episodes:{}};return{action,project,alreadyExists:false};},log)};const episode=safe(inputs.episode,"分集编号",30);
 if(action==="save_story"){const story=String(inputs.story??"").trim();if(!story)throw Error("请提供故事稿");return{outputs:await update(s=>{const p=s.projects[project];if(!p)throw Error("请先创建项目");p.story=story;p.episodes[episode]??={episode,segments:{}};p.episodes[episode].story=story;return{action,project,episode,characters:story.length};},log)};}
 if(action==="save_timing"){const cues=timing(inputs.timing_json);return{outputs:await update(s=>{const p=s.projects[project];if(!p)throw Error("请先创建项目");p.episodes[episode]??={episode,segments:{}};p.episodes[episode].timing=cues;return{action,project,episode,cueCount:cues.length,duration:cues.at(-1).end};},log)};}
 if(action==="add_segment"){const segment=safe(inputs.segment,"段落编号",30);return{outputs:await update(s=>{const p=s.projects[project];if(!p)throw Error("请先创建项目");p.episodes[episode]??={episode,segments:{}};p.episodes[episode].segments[segment]??={segment,images:[]};p.episodes[episode].segments[segment].storyNote=String(inputs.story_note??"");return{action,project,episode,segment};},log)};}
 if(action==="generate_image"){const segment=safe(inputs.segment,"段落编号",30),prompt=String(inputs.image_prompt??"").trim();if(!prompt)throw Error("请提供确认过的配图提示词，包不自行设计");const{state}=await read();if(!state.projects[project]?.episodes?.[episode]?.segments?.[segment])throw Error("请先登记段落");const engine=inputs.image_engine==="gpt_image"?"gpt_image":"moss_image",vals=engine==="moss_image"?{provider:"local",prompt,ratio:inputs.ratio??"16:9 (Widescreen)",mp:inputs.mp??"1",seed:Number(inputs.seed??0)}:{provider:"gpt",prompt,mp:"1",ratio:inputs.ratio??"16:9 (Widescreen)",model:inputs.gpt_model??"gpt-image-2.5-sunburst"};const result=await sceneRun(fw,{key:engine,vals,title:`${project} ${episode} ${segment} 配图`,log,runId,expectType:"image_list"});const imgs=result.media;await update(s=>s.projects[project].episodes[episode].segments[segment].images.push({at:new Date().toISOString(),sceneRunId:result.sceneRunId,images:imgs}),log);return{outputs:{action,project,episode,segment,sceneRunId:result.sceneRunId,images:imgs}};}
 if(action==="edit_image"){const segment=safe(inputs.segment,"段落编号",30),prompt=String(inputs.image_prompt??"").trim();if(!prompt)throw Error("请提供确认过的图生图提示词，包不自行设计");const{state}=await read(),seg=state.projects[project]?.episodes?.[episode]?.segments?.[segment];if(!seg)throw Error("请先登记段落");const anchorRun=(String(inputs.anchor_run_id??"").trim() || seg.images?.at(-1)?.sceneRunId || ""),mediaIndex=Number(inputs.anchor_media_index??0);let ref;if(inputs.reference_asset_id)ref={assetId:String(inputs.reference_asset_id),assetVersion:Number(inputs.reference_asset_version??1)};else if(anchorRun){const saved=await fw.assets.save({name:`${project} ${episode} ${segment} 图生图参考`,source:{runId:anchorRun,outputKey:String(inputs.anchor_output_key??"result"),mediaIndex}});ref=saved?.reference??saved;if(!ref?.assetId)throw Error("锚图未归档成素材，拿不到 assetId");log("info","锚图已归档为素材",{anchorRunId:anchorRun,assetId:ref.assetId,assetVersion:ref.assetVersion});}else throw Error("请提供参考锚图：anchor_run_id（前序文生图/图生图运行）或 reference_asset_id");const r=await sceneRun(fw,{key:"image_to_image",vals:{provider:"gpt",images:[ref],prompt,ratio:inputs.ratio??"16:9 (Widescreen)",mp:"1"},title:`${project} ${episode} ${segment} 图生图`,log,runId,expectType:"image_list"});await update(s=>s.projects[project].episodes[episode].segments[segment].images.push({at:new Date().toISOString(),mode:"i2i",sceneKey:"image_to_image",sceneRunId:r.sceneRunId,anchorRunId:anchorRun||null,referenceAsset:ref,images:r.media}),log);return{outputs:{action,project,episode,segment,sceneKey:"image_to_image",sceneRunId:r.sceneRunId,sceneId:r.sceneId,anchorRunId:anchorRun||null,referenceAsset:ref,images:r.media}};}
 if(action==="make_music"){const caption=String(inputs.music_caption??"").trim();if(!caption)throw Error("请提供音乐描述（原样送进模型，包不代写）");const vals={caption,lyrics:String(inputs.music_lyrics??"[Instrumental]"),duration_seconds:Number(inputs.music_seconds??18),seed:Number(inputs.seed??0)};const r=await sceneRun(fw,{key:"music",vals,title:`${project} ${episode} 配乐`,log,runId,expectType:"audio_list"});await update(s=>{const p=s.projects[project],ep=p.episodes[episode]??(p.episodes[episode]={episode,segments:{}});(ep.bgm??=[]).push({at:new Date().toISOString(),sceneKey:"music",sceneRunId:r.sceneRunId,seconds:vals.duration_seconds,tracks:r.media});},log);return{outputs:{action,project,episode,sceneKey:"music",sceneRunId:r.sceneRunId,sceneId:r.sceneId,seconds:vals.duration_seconds,tracks:r.media}};}
 if (action === "export_edit_package") {
   const { state } = await read();
   const ep = state.projects[project]?.episodes?.[episode];
   if (!ep) throw Error("项目或分集不存在");
   const cues = timing(ep.timing ?? inputs.timing_json);
   const raw = typeof inputs.images_json === "string" ? JSON.parse(inputs.images_json) : inputs.images_json;
   if (!Array.isArray(raw) || !raw.length) throw Error("请提供由素材引用或归档链接组成的图片数组");
   const archivedExt = (value) => {
     if (typeof value !== "string") throw Error("导出只接受本场景包已归档的媒体链接");
     const match = /\/api\/(?:v1\/(?:self\/)?|workflows\/)runs\/[^/]+\/media\/([^/?#]+)$/.exec(value);
     const name = match ? decodeURIComponent(match[1]) : "";
     const ext = /\.([A-Za-z0-9]{2,5})$/.exec(name);
     if (!ext) throw Error("导出媒体必须是已归档链接，且带图片或音频扩展名");
     return "." + ext[1].toLowerCase();
   };
   const imgs = raw.map((image, i) => {
     const source = image?.source ?? image?.path;
     return {
       name: String(image?.name ?? `配图${i + 1}`),
       path: `image-${i + 1}${archivedExt(source)}`,
       source,
       duration: Number(image?.duration),
     };
   });
   if (imgs.some(image => !Number.isFinite(image.duration) || image.duration <= 0)) throw Error("图片展示时长须大于零");
   const audio = inputs.audio_path;
   const audioPath = audio ? "narration" + archivedExt(audio) : "";
   const fps = Number(inputs.fps ?? 25);
   const duration = Number(inputs.duration ?? Math.max(...cues.map(cue => cue.end), imgs.reduce((sum, image) => sum + image.duration, 0)));
   if (!Number.isInteger(fps) || fps < 1 || fps > 120 || !Number.isFinite(duration) || duration <= 0) throw Error("帧率或时长无效");
   const srt = cues.map((cue, i) => `${i + 1}\n${time(cue.start)} --> ${time(cue.end)}\n${cue.text}\n`).join("\n");
   const files = await fw.localExport.writePlan({
     kind: "story-timeline", srt,
     fcpxml: xmlTimeline(`${project} ${episode}`, imgs, audioPath, cues, duration, fps),
     images: imgs.map(image => image.source), audio,
   });
   return { outputs: {
     action, srtPath: files.srt.path, xmlPath: files.fcpxml.path, downloadUrl: files.bundle.path,
     cueCount: cues.length, imageCount: imgs.length, audioIncluded: Boolean(audio), duration, files,
     subtitles: "请在编辑器中导入同包的 subtitles.srt。",
     notice: "解压后从同一目录导入 FCPXML。旁白和转录由用户提供。",
   } };
 }
 throw Error("未知操作");}
 return{async run(args){return run(args);}};
}
export const __test={safe,timing,time,xmlTimeline};
