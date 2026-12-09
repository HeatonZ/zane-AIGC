# Fix AIGC package history pagination

- Scope: list package runs from the code and legacy config sources without truncating either history. Keep existing clients, fields, authorization, IDs, credit and package writes unchanged.
- Approach: use a stable project/owner/time/id query in SQLite, fetch only requested rows, and merge results or query both sources consistently; preserve old cursor acceptance and add stable cursor pagination where justified without surprise. Avoid full JSON materialization on this hot path. Rust is preferred for later isolated CPU or IO hotspots when measured, not for duplicating SQLite's query engine.
- Verification: synthetic >200 entries per source, tied timestamps, multi-page mixed results across both HTTP and MCP where applicable, role/scope isolation and stale/invalid pagination. Verify query work/rows rather than claim production speed. Use isolated fixtures only.
- Risks: dropped or duplicate results, accidentally widened visibility, incompatible existing cursors or misleading totals. No real production operations or unrelated changes.
