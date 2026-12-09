# Preserve complete log lines at the tail window boundary

Scope: correct the existing operations-log tail reader and its service tests. For an oversized file, a window that begins immediately after a newline must retain its first complete line. Number complete lines from one relative to the actual window, before filtering.

Use at most the existing four MiB of log content and one adjacent boundary byte to distinguish partial lines. Keep partial UTF-8/CRLF fragments out of the projection, preserve redaction, filters, bounded output and whole-file reporting, and do not change file allowlists, authorization, HTTP/MCP routes or their response shape.

Verify with generated temporary logs (aligned LF/CRLF, split delimiter, partial Unicode, exact-cap controls and filtered line numbers), the published response schema, and existing administrator access/redaction tests. No deployed service or real log contents are involved. A risk is an off-by-one around a split newline; byte-exact fixtures will exercise both sides of that boundary.
