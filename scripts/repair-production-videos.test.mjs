import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { parseScenePackage } from "../src/lib/sceneTransfer.ts";
import { repairVideoWorkflow, prepareVideoRepair, assertUntargetedWorkspacePreserved, VIDEO_REPAIR_TARGETS } from "./repair-production-videos.mjs";
function fixtureWorkflow(sceneId, reference=false) {
  return {sceneId,name:"视频流程",inputs:[{key:"thought",type:"textarea",required:true},{key:"time",type:"number",required:true},{key:"mp",type:"number"},{key:"ratio",type:"select"},...(reference?[{key:"references",type:"image_list",required:true}]:[])],steps:[
    {id:"generate",name:"内容生成",kind:"capability",capabilityId:"core.llm",inputs:reference?[{key:"input_1",sourceRef:"input.references"}]:[],outputs:[{key:"result",type:"text"}],promptTemplate:"主体与场景：{{input.thought}}",comfyui:{workflowFile:"",bindings:[]}},
    {id:"prompt",name:"提示词",kind:"capability",capabilityId:"core.llm",inputs:[],outputs:[{key:"result",type:"text"}],promptTemplate:"脚本：{{step.generate.outputs.result}}"},
    {id:"video",name:"视频生成",kind:"comfyui",inputs:[{key:"prompt",sourceRef:"step.prompt.outputs.result"}],outputs:[{key:"result",type:"video_list"}],comfyui:{workflowFile:"Zane/video_UI.json",bindings:[{key:"prompt",direction:"input",nodeId:"192",property:"prompt",type:"text",sourceRef:"step.prompt.outputs.result"},{key:"result",direction:"output",nodeId:"1092",property:"video",type:"video_list"}]}},
  ],outputs:[{key:"result",type:"video_list",sourceRef:"step.video.outputs.result"}]};
}
const sceneFixtures=[...VIDEO_REPAIR_TARGETS,{sceneId:"scene_8ea4173e-d278-4703-9bec-418498ace6ee",title:"AI文生视频"},{sceneId:"scene_f439f612-add5-4c8e-a22c-2e2f670ce417",title:"测试comfy"},{sceneId:"scene_4b7b159a-b66c-4a5c-8e44-38ab76a8e6b3",title:"颜域"}];
const workspace={format:"zane-studio.workspace/v1",scenes:sceneFixtures.map(s=>({id:s.sceneId,title:s.title})),workflows:Object.fromEntries(sceneFixtures.map(s=>[s.sceneId,fixtureWorkflow(s.sceneId,s.reference)])),optionPresets:[],drafts:[{id:"preserved-draft",title:"用户草稿"}],sceneVersions:Object.fromEntries(sceneFixtures.map(s=>[s.sceneId,{publishedVersionId:"old-"+s.sceneId,versions:[{id:"old-"+s.sceneId,publishedAt:"2026-09-30T00:00:00.000Z",scene:{id:s.sceneId,title:s.title},workflow:fixtureWorkflow(s.sceneId,s.reference),optionPresets:[]}]}])),revision:7};
const nodes = [{ id: "92", type: "SaveVideo", outputProperties: ["video"] }, { id: "192", type: "MiniMaxH3ReferenceToVideo", outputProperties: ["positive", "LATENT"] }];
const schema = { input: { optional: { ref_images: ["COMFY_AUTOGROW_V3", { template: { prefix: "ref_image_", max: 9 } }] } } };
const workflow = target => workspace.workflows[target.sceneId];

test("scope is limited to the one merged video scene; deprecated scene remains only as an untargeted record", () => {
  assert.equal(VIDEO_REPAIR_TARGETS.length, 1);
  assert.deepEqual(VIDEO_REPAIR_TARGETS.map(target => target.sceneId), ["scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979"]);
  assert.deepEqual(VIDEO_REPAIR_TARGETS.map(target => target.title), ["AI视频生成"]);
  assert.equal(workspace.scenes.filter(scene => scene.id === "scene_8ea4173e-d278-4703-9bec-418498ace6ee").length, 1);
});
test("text video removes only invalid legacy Comfy residue and binds actual SaveVideo output", () => { const original=fixtureWorkflow("scene_8ea4173e-d278-4703-9bec-418498ace6ee",false);const next=repairVideoWorkflow(original,{reference:false});assert.equal(next.steps[0].comfyui,undefined);assert.equal(next.steps[0].promptTemplate,original.steps[0].promptTemplate);assert.equal(original.steps[0].comfyui.workflowFile,"");assert.equal(next.steps[2].comfyui.bindings.find(b=>b.direction==="output").nodeId,"92");assert.deepEqual(next.outputs,original.outputs);assert.deepEqual(next.inputs,original.inputs); });
test("references are wired directly to real H3 image slots and both direct LLM prompt steps", () => { const next=repairVideoWorkflow(workflow(VIDEO_REPAIR_TARGETS[0]),{reference:true});const generation=next.steps[2];const b=generation.comfyui.bindings.find(b=>b.key==="references");assert.equal(b.nodeId,"192");assert.equal(b.property,"ref_images");assert.equal(b.sourceRef,"input.references");assert.equal(b.required,true);assert.equal(b.type,"image_list");assert.ok(generation.inputs.some(i=>i.sourceRef==="input.references"));assert.ok(next.steps.filter(s=>s.capabilityId==="core.llm").every(s=>s.inputs.some(i=>i.sourceRef==="input.references")&&s.promptTemplate.includes("<Picture 1>"))); });
test("repair is idempotent and never duplicates bindings or prompt constraints", () => { const once=repairVideoWorkflow(workflow(VIDEO_REPAIR_TARGETS[0]),{reference:true});assert.deepEqual(repairVideoWorkflow(once,{reference:true}),once); });
test("merged workflow is validated in place instead of being treated as the legacy two-step shape", () => {
  const pkg = parseScenePackage(JSON.parse(readFileSync(new URL("../examples/scenes/reference-to-video-repaired.json", import.meta.url), "utf8")));
  const sceneId = pkg.scene.id;
  const mergedWorkspace = {
    format: "zane-studio.workspace/v1",
    scenes: [{ id: sceneId, title: "AI视频生成" }],
    workflows: { [sceneId]: pkg.workflow },
    optionPresets: [],
    drafts: [],
    sceneVersions: { [sceneId]: { publishedVersionId: "merged-v1", versions: [{ id: "merged-v1", publishedAt: "2026-12-07T00:00:00.000Z", scene: pkg.scene, workflow: pkg.workflow, optionPresets: [] }] } },
    revision: 1,
  };
  const { desired, changes } = prepareVideoRepair(mergedWorkspace, nodes, schema);
  assert.equal(changes.length, 0);
  assert.deepEqual(desired.workflows[sceneId], pkg.workflow);
  const broken = structuredClone(mergedWorkspace);
  broken.workflows[sceneId].steps.find(step => step.id === "tela_reference_video").inputs = [];
  broken.sceneVersions[sceneId].versions[0].workflow = broken.workflows[sceneId];
  assert.throws(() => prepareVideoRepair(broken, nodes, schema), /Ref2VA branch must bind input\.references/);
});
test("merged workflow does not depend on the legacy video_UI graph or H3 schema", () => {
  const pkg = parseScenePackage(JSON.parse(readFileSync(new URL("../examples/scenes/reference-to-video-repaired.json", import.meta.url), "utf8")));
  const sceneId = pkg.scene.id;
  const mergedWorkspace = { format: "zane-studio.workspace/v1", scenes: [{ id: sceneId, title: "AI视频生成" }], workflows: { [sceneId]: pkg.workflow }, optionPresets: [], drafts: [], sceneVersions: { [sceneId]: { publishedVersionId: "merged-v1", versions: [{ id: "merged-v1", publishedAt: "2026-12-07T00:00:00.000Z", scene: pkg.scene, workflow: pkg.workflow, optionPresets: [] }] } }, revision: 1 };
  const { changes } = prepareVideoRepair(mergedWorkspace, [], null);
  assert.equal(changes.length, 0);
});
test("publication plan preserves other scenes, drafts and every old published version", () => { const {desired,changes}=prepareVideoRepair(workspace,nodes,schema);assert.equal(changes.length,1);assertUntargetedWorkspacePreserved(workspace,desired);for(const c of changes)assert.equal(desired.sceneVersions[c.sceneId].versions.length,workspace.sceneVersions[c.sceneId].versions.length+1); });
test("unpublished user edits fail closed rather than being overwritten", () => { const changed=structuredClone(workspace);changed.workflows[VIDEO_REPAIR_TARGETS[0].sceneId].name+=" user edit";assert.throws(()=>prepareVideoRepair(changed,nodes,schema),/Unpublished user edits/); });
test("unknown nonempty legacy configs and ambiguous Comfy graph fail closed", () => { const changed=structuredClone(fixtureWorkflow("scene_8ea4173e-d278-4703-9bec-418498ace6ee",false));changed.steps[0].comfyui.workflowFile="user.json";assert.throws(()=>repairVideoWorkflow(changed,{reference:false}),/nonempty/);assert.throws(()=>prepareVideoRepair(workspace,[...nodes,{id:"93",type:"SaveVideo",outputProperties:["video"]}],schema),/Ambiguous/);assert.throws(()=>prepareVideoRepair(workspace,nodes,{input:{}}),/reference image ports/); });
test("preservation guard detects changes to excluded scenes and draft state", () => { const changed=structuredClone(workspace);changed.workflows["scene_f439f612-add5-4c8e-a22c-2e2f670ce417"].name+="bad";assert.throws(()=>assertUntargetedWorkspacePreserved(workspace,changed),/Unexpected changes/);const changedDraft=structuredClone(workspace);changedDraft.drafts=[];assert.throws(()=>assertUntargetedWorkspacePreserved(workspace,changedDraft),/drafts/); });
test("repaired scene exports round-trip through the real app importer", () => { for(const name of ["text-to-video-repaired","reference-to-video-repaired"]) { const pkg=parseScenePackage(JSON.parse(readFileSync(new URL(`../examples/scenes/${name}.json`,import.meta.url),"utf8")));const generation=pkg.workflow.steps.find(s=>s.kind==="comfyui");assert.equal(generation.comfyui.bindings.find(b=>b.direction==="output").nodeId,"92");if(name.startsWith("reference"))assert.equal(generation.comfyui.bindings.find(b=>b.key==="references").property,"ref_images"); } });
