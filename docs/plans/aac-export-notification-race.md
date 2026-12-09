# AAC media delivery and notification cancellation

Scope is limited to two functional defects: allow valid AAC audio through the existing download and local-export media paths; and treat a superseded delivery claim during webhook dispatch as a stale receipt, not a failed batch. Preserve media validation, authentication, cancellation, retry and real storage or delivery error handling.

Use explicit AAC fixtures and deterministic isolated delivery/cancel races. Check affected entry points and real-fault cases, run full acceptance using temporary directories and local mocks, then record results here and in the PR. No live provider, external webhook, data migration or deployment is part of this change.
