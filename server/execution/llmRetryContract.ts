import type { JsonValue } from "../domain/types.js";

export const CORE_LLM_RETRY_CONTRACT = {
  version: "1",
  capabilityId: "core.llm",
  config: {
    key: "retries",
    type: "integer",
    minimum: 0,
    maximum: 2,
    default: 0,
    meaning: "additional requests after the first request",
  },
  retryableStatus: [408, 429, 500, 502, 503, 504, 524],
  nonRetryable: [
    "authentication_401_403",
    "other_4xx",
    "local_timeout",
    "network_failure",
    "cancellation",
    "json_output_parse_failure",
  ],
  retryableOutput: [
    "text_mode_empty_reply_after_trim",
  ],
  behavior: {
    requestBody: "byte-identical across attempts",
    backoff: "abortable exponential 250ms then 500ms",
    timeout: "all attempts and backoff share one workflow step timeout",
    warnings: "one bounded warning per retry with attempt number and reason; no upstream body or credential",
  },
  sideEffects: "each attempt is one model request and may incur cost; opt-in only",
} as const satisfies JsonValue;
