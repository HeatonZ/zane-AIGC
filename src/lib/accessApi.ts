import {
  AccessApiError,
  currentActorId,
  requestBlob,
  requestJson,
  setCurrentActor,
} from "./httpClient";
import type { BusinessRun, UserAccount } from "./contracts/domainTypes";

export { AccessApiError, currentActorId, setCurrentActor };

export async function accessApi<T>(path: string, options: RequestInit = {}, actorId = currentActorId): Promise<T> {
  return requestJson<T>(path, {
    ...options,
    actorId,
    transportErrorMode: "unknown",
    emptyBodyMode: "require-json",
    fallbackErrorFormat: "access",
  });
}

export async function accessMedia(path: string, actorId = currentActorId, signal?: AbortSignal): Promise<Blob> {
  return requestBlob(path, actorId, signal);
}

export const jsonBody = (value: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(value) });
export interface AccessPage<T> { items: T[]; total?: number; hasMore: boolean; nextCursor?: string; revision?: string }
export type Account = UserAccount;
export interface AvailableScene { sceneId: string; title: string; summary: string; versionId: string; version: string }
export interface UserScene extends AvailableScene {
  description: string;
  fields: Array<{
    key: string;
    label: string;
    type: import("../types").WorkflowFieldType;
    required: boolean;
    hidden: boolean;
    minimum?: number;
    maximum?: number;
    placeholder?: string;
    options?: string[];
    inputMode?: "object_array";
    itemFields?: import("../types").WorkflowObjectArrayItemField[];
  }>;
  inputDefaults: Record<string, unknown>;
  notices: string[];
}
export type OwnRun = BusinessRun;
export interface OwnDraft {
  id: string;
  revision: number;
  sceneId: string;
  versionId: string;
  title: string;
  runTitle?: string;
  updatedAt: string;
  isFavorite: boolean;
}
