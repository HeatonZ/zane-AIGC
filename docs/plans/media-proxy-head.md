# Media proxy HEAD semantics

Scope: the ComfyUI media proxy and its focused HTTP tests only. Metadata-only requests should not download a complete image, audio file, or video via the workbench. Ordinary GET streaming, its error contract, timeouts, and disconnect behavior must remain intact.

Approach: forward HEAD and its supported range/validator headers; relay the real upstream status and representation metadata without streaming a body. For older upstreams that explicitly reject HEAD with 405 or 501, fetch headers using GET and immediately discard/cancel its body. Other upstream errors must not trigger retries.

Verification: use ephemeral loopback test servers and synthetic media. Cover HEAD and GET, byte accounting, 206/304, range and validation headers, method rejection, a real failure, and upstream cancellation. Run the focused test plus the repository check via CI. No live services or assets.

Risk: a GET-only upstream may emit data before cancellation. Guarantee no deliberate drain, not zero network bytes in this compatibility case.
