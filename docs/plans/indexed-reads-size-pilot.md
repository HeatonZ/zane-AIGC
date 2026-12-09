# Indexed reads and compatibility pilot

## Scope and rollback

This change keeps canonical run snapshots and asset records intact. Two partial SQLite asset indexes are built once when the store opens; allow for first-open time and extra disk space in a maintenance window. The owner lookup preserves the catalog's authorization, archive, revision, and cursor checks. Project totals are grouped before reading version payloads; Unicode whitespace and the API's fixed tie ordering are retained.

New and updated runs receive a narrow summary in the same SQLite transaction. The cache is additive, not a new source of truth. Old rows still answer correctly through the original projection without a startup rewrite. To warm existing runs, back up the database, upgrade a copy first, and run:

```sh
node --import tsx scripts/backfill-run-summaries.mjs /path/to/existing/metadata.db
# If interrupted, resume after the last printed rowid:
node --import tsx scripts/backfill-run-summaries.mjs /path/to/existing/metadata.db LAST_COMPLETED_ROWID
```

The command walks 64 keys at a time, never updates the source snapshots, and can be repeated. A rollback binary can read the unchanged schema version; its writes continue to update summaries through database triggers. Production databases were not accessed or migrated.

## Local verification

Baseline `7f552185`, Windows / Node 26.4.0, independent in-memory databases with identical synthetic records. Five warm-up pairs; alternating request order thereafter. Each pair's response was deep-compared before timing. HTTP includes the real Express router, AccessService middleware and full client JSON receipt on loopback. These are not production or generation measurements.

| Workload | Baseline p50/p95 (ms) | Candidate p50/p95 (ms) |
| --- | ---: | ---: |
| User catalog, service; 8,192 assets, 256 equal owners, 2 KiB version parameters, page 24 (29 pairs) | 34.383 / 43.236 | 0.186 / 0.213 |
| Same user catalog, HTTP (25 pairs) | 47.874 / 55.452 | 12.635 / 16.029 |
| User catalog, HTTP; 16 KiB version parameters (25 pairs) | 216.144 / 239.985 | 12.470 / 15.991 |
| Admin project counts, HTTP; same 16 KiB assets (25 pairs) | 214.035 / 231.339 | 4.749 / 16.465 |
| Admin project counts, HTTP; 64 assets, one owner, 2 KiB (35 pairs) | 15.667 / 16.585 | 15.292 / 15.971 |
| Run summary storage, 240 snapshots with 256 KiB input, page 200 (35 pairs) | 14.040 / 25.728 | 0.462 / 0.542 |
| Import one such run (240 alternating inserts per implementation) | 0.213 / 0.317 | 0.810 / 1.163 |

On temporary on-disk copies with 1,024 assets (16 KiB) and 120 runs (128 KiB), first open was 1.2 ms baseline vs 36.0 ms with index creation. Reported SQLite page allocation rose from 32,612 to 32,708 KiB (32,716 KiB after summary backfill); 32-row batches backfilled the fixture in 17 ms. The OS cache was not flushed. A pre-upgrade writer modified a run on the upgraded copy; the next new reader saw its updated summary. These single-machine samples do not establish rollout limits.

The source-reduction pilot shares JSONPath parsing, route registration, public DTOs and settings state, and removes a duplicate compiled module. Maintained sources fell from 60,264 to 59,885 physical lines (net -379); tests are separate. This does not establish that the entire product can be made 100x faster or half as large.
