import { describe, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { defaultScenes } from "./data/scenes";
import { defaultWorkflows } from "./data/workflows";
import type { SceneModule, WorkflowDefinition } from "./types";

const SRC_DIR = path.resolve(import.meta.dir);
const REPO_ROOT = path.resolve(SRC_DIR, "..");
const BUILTIN_DIR = path.join(SRC_DIR, "builtin", "scenes");

// Captured from origin/main a948167747feb0ef179f2cdb9bd4c59daf3dca5d (v0.15.25)
// before moving the example-backed definitions into src/builtin/scenes/.
const BASELINE_SCENES_SHA256 = "cfac2462adf96393ad42cb278afa12838e1d3b98432166b39e893b255f2f433c";
const BASELINE_WORKFLOWS_SHA256 = "3f1b8a1a83a2ba6e7ed859c6a122ad315cbb50913001bea1dd5515fac9d92e9e";

const EXPECTED_SCENE_IDS = [
  "commerce_ai",
  "text_to_image",
  "image_to_image",
  "comic",
  "commerce",
  "basic_image_layout",
  "commerce_pack",
];
const EXPECTED_SCENE_TITLES = [
  "电商套图",
  "基础文生图",
  "基础图生图",
  "漫剧制作",
  "商品展示",
  "基础图片排版（旧版兼容）",
  "电商图包（旧版兼容）",
];
const EXPECTED_WORKFLOW_KEYS = [
  "commerce_ai",
  "basic_image_layout",
  "commerce_pack",
  "comic",
  "commerce",
  "text_to_image",
  "image_to_image",
];
const EXPECTED_WORKFLOW_STEP_IDS: Record<string, string[]> = {
  commerce_ai: ["product_brief", "plan", "plan_contract", "references", "prompt_jobs", "prompts", "render_jobs", "sample", "remaining", "final"],
  basic_image_layout: ["references", "layout"],
  commerce_pack: ["use_ai", "product_brief", "shot_plan", "render_pack"],
  comic: ["script", "storyboard", "keyframes", "video"],
  commerce: ["product_brief", "shotlist", "product_images", "product_video"],
  text_to_image: ["has_reference_images", "reverse_prompt", "prompt_prepare", "text_to_image"],
  image_to_image: ["image_edit_writer", "qwen_image_prompt", "image_to_image"],
};

interface BuiltinPackage {
  scene: { id: string } & Record<string, unknown>;
  workflow: { steps: Array<{ id: string }> } & Record<string, unknown>;
}

interface ModuleReference {
  kind: "import" | "export" | "import-equals" | "dynamic-import" | "require";
  specifier: string;
}

function isProductionSourceFile(name: string): boolean {
  return /\.(?:ts|tsx|js|jsx|mjs)$/.test(name) && !/\.test\.(?:ts|tsx|js|jsx|mjs)$/.test(name);
}

function listProductionSourceFiles(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) return listProductionSourceFiles(full);
    return isProductionSourceFile(entry.name) ? [full] : [];
  });
}

function extractModuleReferences(sourceText: string, fileName: string): ModuleReference[] {
  const scriptKind = fileName.endsWith(".tsx") || fileName.endsWith(".jsx")
    ? ts.ScriptKind.TSX
    : fileName.endsWith(".ts")
      ? ts.ScriptKind.TS
      : ts.ScriptKind.JS;
  const sourceFile = ts.createSourceFile(fileName, sourceText, ts.ScriptTarget.Latest, true, scriptKind);
  const refs: ModuleReference[] = [];

  function visit(node: ts.Node): void {
    if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
      refs.push({ kind: "import", specifier: node.moduleSpecifier.text });
    } else if (ts.isExportDeclaration(node) && node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) {
      refs.push({ kind: "export", specifier: node.moduleSpecifier.text });
    } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference) && node.moduleReference.expression && ts.isStringLiteral(node.moduleReference.expression)) {
      refs.push({ kind: "import-equals", specifier: node.moduleReference.expression.text });
    } else if (ts.isCallExpression(node) && node.arguments.length > 0 && ts.isStringLiteral(node.arguments[0])) {
      if (node.expression.kind === ts.SyntaxKind.ImportKeyword) {
        refs.push({ kind: "dynamic-import", specifier: node.arguments[0].text });
      } else if (ts.isIdentifier(node.expression) && node.expression.text === "require") {
        refs.push({ kind: "require", specifier: node.arguments[0].text });
      }
    }
    ts.forEachChild(node, visit);
  }

  visit(sourceFile);
  return refs;
}

function hasPathSegment(specifier: string, segment: string): boolean {
  return specifier.split("/").includes(segment) || specifier.split("\\").includes(segment);
}

function isInsideDirectory(parent: string, child: string): boolean {
  const relative = path.relative(parent, child);
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
}

function readBuiltinPackage(fileName: string): BuiltinPackage {
  const fullPath = path.join(BUILTIN_DIR, fileName);
  if (!existsSync(fullPath)) {
    throw new Error(`builtin package must exist in production src/: ${path.relative(REPO_ROOT, fullPath)}`);
  }
  return JSON.parse(readFileSync(fullPath, "utf8")) as BuiltinPackage;
}

function canonicalize(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value !== null && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return Object.fromEntries(Object.keys(record).sort().map((key) => [key, canonicalize(record[key])]));
  }
  return value;
}

function canonicalSha256(value: unknown): string {
  return createHash("sha256").update(JSON.stringify(canonicalize(value)), "utf8").digest("hex");
}

describe("frontend builtin scene data module boundaries (AST)", () => {
  test("module reference extractor covers static import, re-export, require and dynamic import", () => {
    const fixture = [
      'import a from "../../examples/scenes/a.json";',
      'export { b } from "../shared/b";',
      'const c = require("../c");',
      'const d = import("../../examples/scenes/d.json");',
      'import e = require("../e");',
    ].join("\n");
    expect(extractModuleReferences(fixture, path.join(SRC_DIR, "fixture.ts"))).toEqual([
      { kind: "import", specifier: "../../examples/scenes/a.json" },
      { kind: "export", specifier: "../shared/b" },
      { kind: "require", specifier: "../c" },
      { kind: "dynamic-import", specifier: "../../examples/scenes/d.json" },
      { kind: "import-equals", specifier: "../e" },
    ]);
  });

  test("all production src module imports stay inside src/ and never reference examples/", () => {
    const files = listProductionSourceFiles(SRC_DIR);
    expect(files.length).toBeGreaterThanOrEqual(100);

    const violations: string[] = [];
    for (const file of files) {
      const refs = extractModuleReferences(readFileSync(file, "utf8"), file);
      for (const ref of refs) {
        if (hasPathSegment(ref.specifier, "examples")) {
          violations.push(`${path.relative(REPO_ROOT, file)}: ${ref.kind} -> ${ref.specifier} (references examples/)`);
          continue;
        }
        if (ref.specifier.startsWith(".")) {
          const resolved = path.resolve(path.dirname(file), ref.specifier);
          if (!isInsideDirectory(SRC_DIR, resolved)) {
            violations.push(`${path.relative(REPO_ROOT, file)}: ${ref.kind} -> ${ref.specifier} resolves outside src/ (${path.relative(REPO_ROOT, resolved)})`);
          }
        }
      }
    }
    expect(violations).toEqual([]);
  });

  test("scenes.ts and workflows.ts load their package data from src/builtin/scenes/", () => {
    const expectedByFile: Record<string, string[]> = {
      "data/scenes.ts": ["basic-image-layout.json", "commerce-ai.json", "commerce-pack.json"],
      "data/workflows.ts": ["basic-image-layout.json", "commerce-ai.json", "commerce-pack.json", "image-to-image-qwen21.json"],
    };
    const relativeFiles = ["data/scenes.ts", "data/workflows.ts"];
    const legacyJs = path.join(SRC_DIR, "data", "workflows.js");
    if (existsSync(legacyJs)) {
      relativeFiles.push("data/workflows.js");
      expectedByFile["data/workflows.js"] = expectedByFile["data/workflows.ts"];
    }

    for (const relative of relativeFiles) {
      const file = path.join(SRC_DIR, relative);
      const refs = extractModuleReferences(readFileSync(file, "utf8"), file);
      expect(refs.length).toBeGreaterThan(0);
      for (const ref of refs) {
        if (!ref.specifier.startsWith(".")) continue;
        const resolved = path.resolve(path.dirname(file), ref.specifier);
        expect(isInsideDirectory(SRC_DIR, resolved), `${relative}: ${ref.specifier} must resolve inside src/`).toBe(true);
      }
      const jsonImports = refs
        .filter((ref) => ref.specifier.endsWith(".json"))
        .map((ref) => path.relative(BUILTIN_DIR, path.resolve(path.dirname(file), ref.specifier)).split(path.sep).join("/"))
        .sort();
      expect(jsonImports).toEqual(expectedByFile[relative]);
    }
  });
});

describe("builtin scene and workflow values match pre-decoupling baseline", () => {
  test("defaultScenes keeps exact count, order, ids, titles and canonical sha256", () => {
    const scenes: SceneModule[] = defaultScenes;
    expect(scenes.length).toBe(7);
    expect(scenes.map((scene) => scene.id)).toEqual(EXPECTED_SCENE_IDS);
    expect(scenes.map((scene) => scene.title)).toEqual(EXPECTED_SCENE_TITLES);
    expect(canonicalSha256(scenes)).toBe(BASELINE_SCENES_SHA256);
  });

  test("defaultWorkflows keeps exact keys, step structure and canonical sha256", () => {
    const workflows: Record<string, WorkflowDefinition> = defaultWorkflows;
    expect(Object.keys(workflows)).toEqual(EXPECTED_WORKFLOW_KEYS);
    const actualSteps = Object.fromEntries(
      Object.entries(workflows).map(([key, workflow]) => [key, workflow.steps.map((step) => step.id)]),
    );
    expect(actualSteps).toEqual(EXPECTED_WORKFLOW_STEP_IDS);
    expect(canonicalSha256(workflows)).toBe(BASELINE_WORKFLOWS_SHA256);
  });

  test("package-backed scene and workflow entries come from the production builtin copies", () => {
    const commerceAi = readBuiltinPackage("commerce-ai.json");
    const basicLayout = readBuiltinPackage("basic-image-layout.json");
    const commercePack = readBuiltinPackage("commerce-pack.json");
    const imageToImage = readBuiltinPackage("image-to-image-qwen21.json");

    expect(commerceAi.scene.id).toBe("commerce_ai");
    expect(commerceAi.workflow.sceneId).toBe("commerce_ai");
    expect(basicLayout.scene.id).toBe("basic_image_layout");
    expect(basicLayout.workflow.sceneId).toBe("basic_image_layout");
    expect(commercePack.scene.id).toBe("commerce_pack");
    expect(commercePack.workflow.sceneId).toBe("commerce_pack");
    expect(imageToImage.scene.id).toBe("image_to_image");
    expect(imageToImage.workflow.sceneId).toBe("image_to_image");

    expect(defaultScenes.find((scene) => scene.id === "commerce_ai")).toEqual(commerceAi.scene as unknown as SceneModule);
    expect(defaultScenes.find((scene) => scene.id === "basic_image_layout")).toEqual({
      ...basicLayout.scene,
      title: "基础图片排版（旧版兼容）",
      summary: "仅兼容已发布快照与历史运行；新场景直接绑定已授权媒体并用 core.code 处理数据",
    } as unknown as SceneModule);
    expect(defaultScenes.find((scene) => scene.id === "commerce_pack")).toEqual({
      ...commercePack.scene,
      title: "电商图包（旧版兼容）",
      summary: "仅保留旧图包协议与旧排版；新场景用直连 core.llm + core.code + ComfyUI 直接生成完整成图",
      description: "已有图包流程保留；新场景用通用逐项执行 + 基础ComfyUI 直接生成包含文字与版式的完整图片，数据编排用 core.code，不为每个商品场景定制执行器。",
    } as unknown as SceneModule);

    expect(defaultWorkflows.commerce_ai).toEqual(commerceAi.workflow as unknown as WorkflowDefinition);
    expect(defaultWorkflows.basic_image_layout).toEqual(basicLayout.workflow as unknown as WorkflowDefinition);
    expect(defaultWorkflows.commerce_pack).toEqual(commercePack.workflow as unknown as WorkflowDefinition);
    expect(defaultWorkflows.image_to_image).toEqual(imageToImage.workflow as unknown as WorkflowDefinition);
  });
});
