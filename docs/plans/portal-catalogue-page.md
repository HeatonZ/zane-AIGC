# Paginate the portal service directory

- Follow the current authenticated catalogue cursor on demand. Preserve server order, deduplicate overlapping pages and avoid prefetching every service.
- Make one initial catalogue read, cancel stale page/session reads, and preserve single-service auto-entry, deep links and returning to the directory.
- Exercise the real portal in the existing isolated browser fixture, including a 51st service, rapid/retried requests and delayed responses after account or page changes. No backend, authentication or deployment changes.
