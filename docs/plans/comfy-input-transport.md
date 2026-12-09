# Share the ComfyUI input upload transport

- Replace the duplicated final image, video and audio multipart upload with one transport. Keep the existing wire protocol, source selection, limits, AAC handling, timeout phase, cancellation, receipts and media-specific errors.
- The existing Blob already snapshots its input. Avoid one extra payload-sized copy for ordinary buffers, preserve byte offsets and take a safe copy of shared memory. Do not change streaming or use a live backend.
- Strengthen the existing loopback upload regression, compare behavior and resource use, and run the repository checks. No provider generation, external credentials, migrations or deployment.
