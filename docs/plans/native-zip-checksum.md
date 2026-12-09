# Use the runtime checksum for STORE archives

Scope: change only the shared ZIP writer's CRC-32 implementation and its existing ZIP regression test. Keep the public/legacy import, one-argument call, numeric result, entry ordering, ZIP record layout and limits unchanged.

Use Node's built-in CRC-32 for Buffer and Uint8Array views without copying; preserve the existing byte coercion for numeric lists. The repository requires Node 24 or newer, which includes this API. No new package or external executable is needed at runtime.

Verify known unsigned checksums, sliced views, normal arrays, empty input and the exact bytes of a previously produced archive. Compare synthetic file-backed archives and an independent reader outside the test suite; check both healthy and damaged inputs. Keep timing data out of pass/fail tests.

Risk: a CRC mismatch would make otherwise intact archives unreadable. The change is acceptable only with byte-identical ZIP records. CPU and hot-file timings are workload-specific and do not imply an application-wide speedup.
