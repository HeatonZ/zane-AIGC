import { md5 } from "js-md5";
import { createSceneWorkflow } from "../data/workflows";
import { createId } from "./ids";
const MAX_SCENE_VERSIONS = 10;
const VERSION_HASH_LENGTH = 8;
function referencedPresetIds(workflow) {
    const ids = new Set();
    workflow.inputs.forEach((input) => {
        if (input.optionPresetId)
            ids.add(input.optionPresetId);
    });
    workflow.steps.forEach((step) => step.comfyui?.bindings.forEach((binding) => {
        if (binding.sourceInputFormat?.optionPresetId)
            ids.add(binding.sourceInputFormat.optionPresetId);
    }));
    return ids;
}
function versionContent(scene, workflow, optionPresets) {
    const presetIds = referencedPresetIds(workflow);
    return {
        scene,
        workflow: { ...workflow, sceneId: scene.id },
        optionPresets: optionPresets.filter((preset) => presetIds.has(preset.id)).sort((left, right) => left.id.localeCompare(right.id)),
    };
}
function sortJsonKeys(value) {
    if (Array.isArray(value))
        return value.map(sortJsonKeys);
    if (value && typeof value === "object") {
        const record = value;
        return Object.fromEntries(Object.keys(record).sort().map((key) => [key, sortJsonKeys(record[key])]));
    }
    return value;
}
function shortMd5(value) {
    return md5(JSON.stringify(sortJsonKeys(value)) ?? "").slice(0, VERSION_HASH_LENGTH);
}
export function sceneVersionHash(scene, workflow, optionPresets) {
    return shortMd5(versionContent(scene, workflow, optionPresets));
}
export function createSceneVersion(scene, workflow, optionPresets) {
    const content = structuredClone(versionContent(scene, workflow, optionPresets));
    return {
        id: createId(),
        version: shortMd5(content),
        publishedAt: new Date().toISOString(),
        ...content,
    };
}
export function sceneDraftMatchesVersion(scene, workflow, optionPresets, version) {
    if (!version)
        return false;
    const draftHash = shortMd5(versionContent(scene, workflow, optionPresets));
    return draftHash === version.publication?.draftContentHash || draftHash === shortMd5(versionContent(version.scene, version.workflow, version.optionPresets));
}
export function initialSceneVersions(scenes, workflows, optionPresets) {
    return Object.fromEntries(scenes.map((scene) => {
        const workflow = workflows[scene.id] ?? createSceneWorkflow(scene);
        const version = createSceneVersion(scene, workflow, optionPresets);
        return [scene.id, { publishedVersionId: version.id, versions: [version] }];
    }));
}
export function publishedSceneVersion(record) {
    if (!record?.publishedVersionId)
        return undefined;
    return record.versions.find((version) => version.id === record.publishedVersionId);
}
export function publishSceneVersion(record, scene, workflow, optionPresets) {
    const currentRecord = record ?? { publishedVersionId: null, versions: [] };
    const currentPublished = publishedSceneVersion(currentRecord);
    if (sceneDraftMatchesVersion(scene, workflow, optionPresets, currentPublished)) {
        return { record: currentRecord, version: currentPublished, created: false };
    }
    const version = createSceneVersion(scene, workflow, optionPresets);
    const versions = [...currentRecord.versions, version]
        .sort((left, right) => left.publishedAt.localeCompare(right.publishedAt))
        .slice(-MAX_SCENE_VERSIONS);
    return {
        record: { publishedVersionId: version.id, versions },
        version,
        created: true,
    };
}
function sameOptions(left, right) {
    return left.length === right.length && left.every((option, index) => option === right[index]);
}
function remapWorkflowPresetIds(workflow, presetIds) {
    const mapPresetId = (id) => id ? presetIds.get(id) ?? id : undefined;
    return {
        ...structuredClone(workflow),
        inputs: workflow.inputs.map((input) => ({ ...input, optionPresetId: mapPresetId(input.optionPresetId) })),
        steps: workflow.steps.map((step) => ({
            ...step,
            comfyui: step.comfyui ? {
                ...step.comfyui,
                bindings: step.comfyui.bindings.map((binding) => ({
                    ...binding,
                    sourceInputFormat: binding.sourceInputFormat ? {
                        ...binding.sourceInputFormat,
                        optionPresetId: mapPresetId(binding.sourceInputFormat.optionPresetId),
                    } : binding.sourceInputFormat,
                })),
            } : step.comfyui,
        })),
    };
}
export function restoreSceneVersionDraft(version, existingOptionPresets) {
    const existingById = new Map(existingOptionPresets.map((preset) => [preset.id, preset]));
    const presetIds = new Map();
    const additions = [];
    version.optionPresets.forEach((preset) => {
        const existing = existingById.get(preset.id);
        if (!existing) {
            presetIds.set(preset.id, preset.id);
            additions.push(structuredClone(preset));
            return;
        }
        if (existing.name === preset.name && sameOptions(existing.options, preset.options)) {
            presetIds.set(preset.id, preset.id);
            return;
        }
        const newId = `option_preset_${createId()}`;
        presetIds.set(preset.id, newId);
        additions.push({ ...structuredClone(preset), id: newId });
    });
    return {
        scene: structuredClone(version.scene),
        workflow: { ...remapWorkflowPresetIds(version.workflow, presetIds), sceneId: version.scene.id },
        optionPresets: [...existingOptionPresets, ...additions],
    };
}
