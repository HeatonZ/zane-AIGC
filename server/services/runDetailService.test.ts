import assert from "node:assert/strict";
import test from "node:test";
import { randomUUID } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import sharp from "sharp";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";
import { harness } from "../testing/testSupport.js";
import { RunMediaExportService } from "./runMediaExportService.js";
import type { JsonValue, RunRecord } from "../domain/types.js";
import { businessRun, businessRunInputs, runReceipt, withRunReceipt } from "./runDetailService.js";
import { runInputQuery } from "../ai/accessSchemas.js";
function fixture(): RunRecord {
  return { runId: randomUUID(), sceneId: "business", workflowName: "业务流程", status: "waiting", createdAt: "2026-10-04T01:00:00.000Z", startedAt: "2026-10-04T01:00:00.000Z",
    workflow: { publishedScene: {versionId:"fixed",version:"v1",publishedAt:"2026-10-01T00:00:00Z"}, inputs: [{ key:"text",type:"text",required:true },{key:"list",type:"json"},{key:"object",type:"json"},{key:"missing",type:"text"}],
      steps:[{id:"first",name:"第一步",kind:"fake",promptTemplate:"PRIVATE_PROMPT",outputs:[{key:"result",type:"text"}]},{id:"later",name:"后续步骤",kind:"fake"}],outputs:[{key:"final",type:"text",sourceRef:"step.later.outputs.result"}] },
    inputValues: {text:"😀甲乙丙丁",list:[0,1,2,3],object:{workflow:"业务键",parameters:{setting:1}}},
    steps:[{stepId:"first",name:"第一步",status:"completed",outputs:{result:"middle"},review:{id:"confirm",status:"pending"},items:[{index:0,value:null,status:"completed"},{index:1,value:null,status:"failed",error:"F:/internal/private.txt"}]}],
    pendingReview:{id:"confirm",stepId:"first",name:"确认第一步",createdAt:"2026-10-04T01:00:02Z"},outputs:[],artifacts:{directory:"F:/private",inputs:"",workflow:"",runtime:"",output:""} };
}
test("业务详情包含未来步骤和逐项计数，不把待审核当完成；revision稳定且不夹带输入/提示词/内部错误",()=>{
  const record=fixture();const view=businessRun(record,"2026-10-04T01:00:01.000Z");
  assert.equal(view.steps.length,2);assert.equal(view.steps[1].status,"pending");assert.equal(view.progress.total,2);assert.equal(view.progress.settled,1);
  assert.equal(view.steps[0].reviewStatus,"pending");assert.equal(view.steps[0].itemProgress?.failed,1);assert.equal(view.queueDurationMs,1000);assert.equal(view.outputCount,0);
  assert.equal(view.revision,businessRun(record,"2026-10-04T01:00:01.000Z").revision);assert.doesNotMatch(JSON.stringify(view),/PRIVATE_PROMPT|private.txt|业务键|F:\/|middle/);
  record.steps[0].status="failed";assert.notEqual(view.revision,businessRun(record).revision);
});
test("部分成功步骤计入partial与settled，运行仍按completed读取结果",()=>{
  const record=fixture();record.pendingReview=undefined;record.steps[0].status="completed_with_errors";record.status="completed";record.finishedAt="2026-10-04T01:05:00.000Z";
  const view=businessRun(record);
  assert.equal(view.steps[0].status,"completed_with_errors");assert.equal(view.progress.partial,1);assert.equal(view.progress.settled,1);assert.equal(view.nextAction,"read_outputs");
});
test("排队占位startedAt不冒充实际开始；无事件的历史时间明确缺失，总历时含等待",()=>{
  const record=fixture();record.status="queued";let view=businessRun(record);assert.ok(!("startedAt" in view));assert.ok(!("queueDurationMs" in view));
  record.status="cancelled";record.finishedAt="2026-10-04T01:01:05.000Z";view=businessRun(record);assert.ok(!("startedAt" in view));assert.equal(view.totalDurationMs,65000);
});
test("原始输入按Unicode码点/数组项/对象键分段；missing与null不混淆，业务键不被删除",()=>{
  const record=fixture();let page=businessRunInputs(record,runInputQuery.parse({inputKey:"text",valueLimit:2}));assert.equal(page.inputs[0].value,"😀甲");assert.equal(page.inputs[0].valuePage.total,5);assert.equal(page.inputs[0].valuePage.nextValueOffset,2);assert.equal(page.inputs[0].valuePage.complete,false);
  page=businessRunInputs(record,runInputQuery.parse({inputKey:"text",valueOffset:2,valueLimit:3}));assert.equal(page.inputs[0].value,"乙丙丁");assert.equal(page.inputs[0].valuePage.hasMore,false);assert.equal(page.inputs[0].valuePage.pageSize,3);
  page=businessRunInputs(record,runInputQuery.parse({inputKey:"list",valueOffset:1,valueLimit:2}));assert.deepEqual(page.inputs[0].value,[1,2]);
  page=businessRunInputs(record,runInputQuery.parse({inputKey:"object",valueLimit:1}));assert.deepEqual(page.inputs[0].value,{workflow:"业务键"});
  page=businessRunInputs(record,runInputQuery.parse({inputKey:"missing"}));assert.equal(page.inputs[0].present,false);assert.equal(page.inputs[0].valuePage.total,0);assert.ok(!("value" in page.inputs[0]));
  record.inputValues.missing=null;assert.equal(businessRunInputs(record,runInputQuery.parse({inputKey:"missing"})).inputs[0].value,null);
  assert.throws(()=>businessRunInputs(record,runInputQuery.parse({inputKey:"unknown"})),(error:any)=>error.code==="INPUT_NOT_AVAILABLE");
});
test("输入目录游标绑定运行/查询/revision，页面结束和超出值边界明确，旧快照不拼接",()=>{
  const record=fixture();const query=runInputQuery.parse({limit:1});const first=businessRunInputs(record,query);assert.equal(first.hasMore,true);
  const second=businessRunInputs(record,{...query,cursor:first.nextCursor});assert.equal(second.inputs[0].key,"list");
  assert.throws(()=>businessRunInputs({...record,runId:randomUUID()},{...query,cursor:first.nextCursor}),(error:any)=>error.code==="INVALID_CURSOR");
  assert.throws(()=>businessRunInputs(record,{...query,cursor:first.nextCursor,valueLimit:1}),(error:any)=>error.code==="INVALID_CURSOR");
  record.inputValues.text="changed";assert.throws(()=>businessRunInputs(record,{...query,cursor:first.nextCursor}),(error:any)=>error.code==="RESULT_PAGE_CHANGED");
  const past=businessRunInputs(record,runInputQuery.parse({inputKey:"list",valueOffset:100}));assert.deepEqual(past.inputs[0].value,[]);assert.equal(past.inputs[0].valuePage.count,0);assert.equal(past.inputs[0].valuePage.hasMore,false);
});
test("输入单页共享字节预算和metadata_only明确省略；媒体引用不暴露preview/locator/path",()=>{
  const record=fixture();record.workflow.inputs=[{key:"a",type:"text"},{key:"b",type:"text"},{key:"image",type:"image"}];record.inputValues={a:"x".repeat(700),b:"y".repeat(700),image:{assetId:"owned",assetVersion:2,assetName:"参考图",previewUrl:"https://internal/secret",path:"F:/internal/private.png"}};
  const page=businessRunInputs(record,runInputQuery.parse({maxValueBytes:1024}));assert.equal(page.inputs[1].valueOmitted,true);assert.equal(page.inputs[1].omissionReason,"value_byte_limit");assert.doesNotMatch(JSON.stringify(page),/internal|secret|private.png|previewUrl/);
  const meta=businessRunInputs(record,runInputQuery.parse({includeValues:false}));assert.equal(meta.inputs[0].omissionReason,"metadata_only");assert.ok(!("value" in meta.inputs[0]));
  assert.ok(page.inputs.reduce((n,item)=>n+(item.valueOmitted?0:item.valueBytes),0)<=1024);
});

test("业务摘要只暴露警告数量，不将建议当成失败或泄漏警告正文", () => {
  const record = fixture();
  assert.ok(!("warningCount" in businessRun(record).steps[0]));
  record.steps[0].warnings = ["PRIVATE_WARNING_BODY"];
  record.steps[0].items![0].warnings = ["PRIVATE_ITEM_WARNING", "第二条建议"];
  const view = businessRun(record);
  assert.equal(view.steps[0].warningCount, 3);
  assert.equal(view.steps[0].status, "completed");
  assert.equal(view.status, "waiting");
  assert.doesNotMatch(JSON.stringify(view), /PRIVATE_WARNING_BODY|PRIVATE_ITEM_WARNING|第二条建议/);
  assert.ok(!("warningCount" in view.steps[1]));
  record.steps[0].items![0].warnings!.push("新的建议");
  assert.notEqual(businessRun(record).revision, view.revision);
});

test("运行回执来自固定运行快照、输入与素材有界省略，选择器及revision契约可回读", () => {
  const record=fixture();record.status="completed";
  record.workflow.publishedScene={versionId:"fixed-version",version:"v7",publishedAt:"2026-10-01T00:00:00Z"};
  record.workflow.inputs=[{key:"reference",type:"image_list",required:true},...Array.from({length:30},(_,i)=>({key:`field-${i}`,type:"text"}))];
  record.inputValues={reference:[{assetId:"asset-a",assetVersion:3,assetName:"reference",previewUrl:"https://secret.invalid/x",path:"F:/private/a.png"}],private:"PRIVATE_VALUE"};
  record.outputs=[{key:"final-image",label:"成图",type:"image_list",value:["internal-locator"]}];
  record.steps[0].outputTypes={picture:"image_list"};record.steps[0].outputs={picture:"internal-locator"};
  record.resumedFromRunId="prior-run";record.steps[0].reusedFromRunId="actual-source";
  const receipt=runReceipt(record,"owner","2026-10-04T01:00:01.000Z");
  assert.equal(receipt.runId,record.runId);assert.equal(receipt.snapshot.versionId,"fixed-version");
  assert.equal(receipt.inputs.fields.length,24);assert.equal(receipt.inputs.fieldsOmitted,7);assert.ok(receipt.inputs.fields.every(field=>field.valueOmitted));
  assert.deepEqual(receipt.fixedAssets.references[0],{assetId:"asset-a",assetVersion:3,assetName:"reference",source:{origin:"recorded_input_field",fieldKey:"reference"}});
  assert.equal(receipt.artifacts.mediaExport.available,true);assert.equal(receipt.artifacts.mediaExport.selector.tool,"get_own_run_media_export");
  assert.equal(receipt.artifacts.imagePreview.selector.tool,"get_own_run_image");assert.equal(receipt.reuse.state,"recorded");
  assert.deepEqual(receipt.reuse.sources.map(source=>source.kind),["resume","step_reuse"]);
  const receiptJson=JSON.stringify(receipt);for(const forbidden of ["PRIVATE_VALUE","private","secret.invalid","F:/","internal-locator","PRIVATE_PROMPT"]) assert.ok(!receiptJson.includes(forbidden),forbidden);
  assert.equal(withRunReceipt(record,"operator").receipt.access,"operator");
  assert.equal(receipt.revision,runReceipt(record,"owner","2026-10-04T01:00:01.000Z").revision);
});

test("旧运行与缺失快照明确unknown、不读取当前场景或祖先；回执状态沿用原nextAction",()=>{
  const record=fixture();record.workflow.publishedScene=undefined;record.status="queued";record.resumedFromRunId=undefined;
  const receipt=runReceipt(record,"owner");
  assert.equal(receipt.snapshot.source,"historical_snapshot_unknown");assert.equal(receipt.snapshot.versionId,null);
  assert.equal(receipt.status,"queued");assert.equal(receipt.nextAction,"wait");assert.equal(receipt.reuse.state,"none_recorded");
  record.inputValues={oldMedia:"F:/old/path.png"};record.workflow.inputs=[{key:"oldMedia",type:"image"}];
  const unknown=runReceipt(record,"owner");assert.deepEqual(unknown.fixedAssets.unknownFields,[{fieldKey:"oldMedia",reason:"legacy_or_runtime_locator_omitted"}]);
  assert.deepEqual(unknown.fixedAssets.references,[]);
  record.status="waiting";assert.equal(runReceipt(record,"owner").nextAction,"review");
});

test("权威回执只列出终态可读取的步骤图片，并保留逐项来源与媒体 revision", async t => {
  const { settings, store } = await harness(t);
  const run = fixture(), project = settings.projectDirectory;
  run.status = "failed"; run.ownerUserId = "fixture-owner"; delete run.pendingReview;
  const directory = path.join(runArtifactPaths(project, run.runId).directory, "outputs", "media");
  await mkdir(directory, { recursive: true });
  const png = await sharp({ create: { width: 1, height: 1, channels: 3, background: "#623" } }).png().toBuffer();
  await writeFile(path.join(directory, "fixture-private-image.png"), png);
  const url = `/api/v1/runs/${run.runId}/media/fixture-private-image.png`, picture = [url];
  const wrapped = (items: JsonValue[]): JsonValue => ({ kind: "media", __zaneRuntime: "media", mediaKind: "image", items });
  const rejected: Record<string, JsonValue> = {
    empty: [], nested: [[]], emptyWrapped: wrapped([]), malformed: { note: "PRIVATE_INTERNAL" }, numeric: 3,
    remote: ["https://example.invalid/unused.png"], foreign: [url.replace(run.runId, randomUUID())],
    mixed: [url, { url: "https://example.invalid/unused.png" }], tooMany: Array(145).fill(url),
  };
  run.outputs = [{ key: "summary", type: "text", label: "Summary", value: "PRIVATE_TEXT" }];
  run.steps = [
    { stepId: "render", name: "Render", status: "completed",
      outputTypes: { picture: "image_list", audio: "audio", untyped: "IMAGE", ...Object.fromEntries(Object.keys(rejected).map(key => [key, "image_list"])) },
      outputs: { picture, audio: "PRIVATE_AUDIO", untyped: picture, ...rejected } },
    { stepId: "batch", name: "Batch", status: "failed", outputTypes: { picture: "image_list" }, items: [
      { index: 2, status: "completed", value: null, outputs: { picture: wrapped([{ id: "fixture", kind: "image", locator: { type: "url", value: url } }]) } },
      { index: 7, status: "failed", value: null, outputs: { picture }, error: "PRIVATE_ERROR" },
    ] },
    { stepId: "unused", name: "Unused", status: "failed", outputTypes: { picture: "image_list" }, outputs: { picture } },
  ];
  store.importRun(project, run);
  const saved = store.getRun(project, run.runId)!;
  const media = new RunMediaExportService(async () => settings, async (root, id) => store.getRun(root, id));
  const expected = [{ stepId: "render", outputKey: "picture" }, { stepId: "batch", itemIndex: 2, outputKey: "picture" }];
  for (const owner of [true, false]) {
    const receipt = owner ? businessRun(saved).receipt : withRunReceipt(saved, "operator").receipt;
    const preview = receipt.artifacts.imagePreview;
    assert.equal(preview.available, true); assert.deepEqual(preview.selector.candidates, expected);
    assert.equal(preview.selector.tool, owner ? "get_own_run_image" : "get_run_image");
    assert.equal(preview.selector.requiresRevisionFrom, owner ? "get_own_run_media_export" : "get_run_media_export");
    assert.doesNotMatch(JSON.stringify(receipt), /fixture-private-image\.png|PRIVATE_|data:image/);
    const own = (selected: RunRecord) => { assert.equal(selected.runId, saved.runId); if (owner) assert.equal(selected.ownerUserId, "fixture-owner"); };
    for (const selection of preview.selector.candidates) {
      const manifest = await media.prepare(saved.runId, selection, own, owner);
      const query = { ...selection, mediaIndex: 0, revision: manifest.data.revision };
      assert.deepEqual((await media.prepareImage(saved.runId, query, own, owner)).bytes, png);
      await assert.rejects(media.prepareImage(saved.runId, { ...query, revision: "0".repeat(64) }, own, owner), { code: "MEDIA_EXPORT_CHANGED" });
      await assert.rejects(media.prepareImage(saved.runId, query, () => { throw new Error("fixture access revoked"); }, owner), /fixture access revoked/);
    }
  }
  for (const key of ["empty", "nested", "emptyWrapped"]) await assert.rejects(media.prepare(saved.runId, { stepId: "render", outputKey: key }), { code: "OUTPUT_NOT_AVAILABLE" });
  for (const key of ["malformed", "numeric", "remote", "foreign", "mixed"]) await assert.rejects(media.prepare(saved.runId, { stepId: "render", outputKey: key }), { code: "INVALID_MEDIA_EXPORT_SOURCE" });
  await assert.rejects(media.prepare(saved.runId, { stepId: "render", outputKey: "untyped" }), { code: "INVALID_MEDIA_EXPORT" });
  await assert.rejects(media.prepare(saved.runId, { stepId: "batch", itemIndex: 7, outputKey: "picture" }), { code: "OUTPUT_NOT_AVAILABLE" });
  const other = new RunMediaExportService(async () => ({ ...settings, projectDirectory: path.join(project, "other") }), async (root, id) => store.getRun(root, id));
  await assert.rejects(other.prepare(saved.runId, expected[0]!), { code: "OBJECT_NOT_FOUND" });
  // Legacy JSON can lack required indexes; never turn an item into an aggregate or a step into a final selector.
  const legacy = JSON.parse(JSON.stringify({ ...saved, steps: [
    { ...saved.steps[0], stepId: undefined },
    { ...saved.steps[1], items: [null, undefined, "2", -1, 0.5].map(index => ({ ...saved.steps[1]!.items![0], index })) },
    { ...saved.steps[0], stepId: "duplicate", outputs: {} }, { ...saved.steps[0], stepId: "duplicate" },
    { ...saved.steps[1], stepId: "duplicateItem", items: [{ ...saved.steps[1]!.items![0], outputs: {} }, saved.steps[1]!.items![0]] },
  ] })) as RunRecord;
  for (const view of ["owner", "operator"] as const) assert.deepEqual(runReceipt(legacy, view).artifacts.imagePreview.selector.candidates, []);
  await assert.rejects(media.prepare(saved.runId, { stepId: "render", outputKey: "tooMany" }), { code: "MEDIA_EXPORT_TOO_LARGE" });
  const waiting = runReceipt({ ...saved, status: "waiting" });
  assert.equal(waiting.artifacts.imagePreview.available, false); assert.deepEqual(waiting.artifacts.imagePreview.selector.candidates, []);
  const final = { key: "first", type: "image_list", label: "Final", value: picture };
  assert.deepEqual(runReceipt({ ...saved, outputs: [final] }).artifacts.imagePreview.selector.candidates, [{ outputKey: "first" }, ...expected]);
  const many = Array.from({ length: 52 }, (_, index) => ({ ...final, key: "final" + index }));
  assert.deepEqual(runReceipt({ ...saved, outputs: many }).artifacts.imagePreview.selector.candidates,
    many.slice(0, 50).map(output => ({ outputKey: output.key })));
});
