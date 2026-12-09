# Workspace reference lookup

## Scope
Reduce the work the Studio does when applying workspace edits or save receipts to long lists. Keep the existing save protocol and merge rules unchanged.

## Approach
Use a per-array first-match index only for large keyed lists. Keep positional matching for records without an ID, direct scanning for small lists, incoming order, and unchanged object references. Extend the existing workspace-sync identity regression rather than adding a new suite.

## Verification and risk
Compare values and reference identity across reorders, duplicate and missing IDs, unchanged inputs, size boundaries, and stale receipts. Exercise actual Studio edits, HTTP save receipts, and visible rendering with synthetic small and large workspaces; check temporary memory cost. Full repository acceptance and exact Windows CI are required before merge. No production data, providers, or deployment.
