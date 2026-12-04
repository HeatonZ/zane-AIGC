import { LlmOutputParseError } from "./llmOutput.js";

export function isTransientItemFailure(error: unknown) {
  return error instanceof LlmOutputParseError && error.transient && !isCancellationFailure(error);
}

/** Cancellation is never a retryable failure, whatever layer produced it. */
export function isCancellationFailure(error: unknown) {
  return error instanceof Error && error.name === "AbortError";
}
