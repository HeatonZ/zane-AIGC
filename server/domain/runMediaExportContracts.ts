import * as z from "zod/v4";
export const runMediaExportQuery = z.object({
  outputKey: z.string().regex(/^[a-zA-Z0-9_-]{1,128}$/),
  stepId: z.string().regex(/^[a-zA-Z0-9_-]{1,128}$/).optional(),
  itemIndex: z.coerce.number().int().nonnegative().optional(),
}).strict();
export const runMediaArchiveQuery = runMediaExportQuery.extend({ revision: z.string().regex(/^[a-f0-9]{64}$/) }).strict();
export const runMediaImageQuery = runMediaExportQuery.extend({
  revision: z.string().regex(/^[a-f0-9]{64}$/),
  mediaIndex: z.coerce.number().int().min(0).max(143).default(0),
}).strict();
/** One archived image or audio file returned as saveable bytes (no ZIP). */
export const runMediaFileQuery = runMediaImageQuery;
/** Admin-only: copy one archived image or audio file into the configured local-export root. */
export const runMediaLandingRequest = runMediaExportQuery.extend({
  revision: z.string().regex(/^[a-f0-9]{64}$/),
  mediaIndex: z.coerce.number().int().min(0).max(143).default(0),
  target: z.string().min(1).max(1024).describe("导出根目录内的目标路径；可相对根目录，绝对路径也必须落在根内并以受支持媒体扩展名结尾"),
  onConflict: z.enum(["overwrite", "skip", "fail"]).default("skip").describe("目标已存在时：skip=保留并报告，overwrite=原子替换，fail=409"),
}).strict();
export const runMediaExportSchema = z.object({
  schemaVersion: z.literal(1), runId: z.uuid(), outputKey: z.string(), stepId: z.string().optional(), itemIndex: z.int().nonnegative().optional(),
  revision: z.string().regex(/^[a-f0-9]{64}$/), incomplete: z.boolean(), fileCount: z.int().min(1).max(144), totalBytes: z.int().nonnegative(),
  downloadUrl: z.string(), nextAction: z.literal("download_archive"),
}).strict();
export const runMediaLandingSchema = z.object({
  schemaVersion: z.literal(1), runId: z.uuid(), outputKey: z.string(), stepId: z.string().optional(), itemIndex: z.int().nonnegative().optional(),
  mediaIndex: z.int().min(0).max(143), revision: z.string().regex(/^[a-f0-9]{64}$/),
  mediaKind: z.enum(["image", "audio"]), mimeType: z.string().min(1),
  root: z.string().min(1), path: z.string().min(1), bytes: z.int().positive(), mediaBytes: z.int().positive(), sha256: z.string().regex(/^[a-f0-9]{64}$/), fileSha256: z.string().regex(/^[a-f0-9]{64}$/),
  status: z.enum(["written", "overwritten", "skipped_identical", "skipped_existing"]),
  nextAction: z.literal("verify_saved_file"),
}).strict();
export type RunMediaExportQuery = z.infer<typeof runMediaExportQuery>;
export type RunMediaImageQuery = z.infer<typeof runMediaImageQuery>;
export type RunMediaFileQuery = z.infer<typeof runMediaFileQuery>;
export type RunMediaLandingRequest = z.infer<typeof runMediaLandingRequest>;
export type RunMediaExport = z.infer<typeof runMediaExportSchema>;
export type RunMediaLanding = z.infer<typeof runMediaLandingSchema>;
