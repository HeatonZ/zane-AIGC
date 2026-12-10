# Optional Bun/Vite development with one hot-swappable Node handler

## Scope
Add an opt-in `npm run dev:bun` entry for the existing frontend and API. Run the locally locked Vite/React development server under an installed Bun, without installing packages or changing the npm lock. The API stays on Node. Default npm development, production build/start, upgrades and CI remain unchanged.

## Approach
Keep the listener, SQLite, job queue, MCP sessions, authorization and request validation in the existing Node owner. Only the trusted leaf backing `GET /api/v1/maintenance/bottleneck-report` is eligible for in-process replacement in this development mode. Pin a handler for each request; validate a new version before publication and keep the last usable version on reload failure. Other backend changes retain the existing restart behavior. There is no reload URL or caller-selected module.

## Verification and risks
Use temporary data, loopback ports and controlled fixtures. Test the real development command, Vite/React refresh without losing UI state, stable API process/listener, an in-flight old request versus a new request, and a rejected candidate. Preserve authorization, query errors, cache headers and the existing HTTP/MCP report contract. Check shutdown, repeated saves and the absence of a production watcher; run the existing full acceptance gate. This is not general backend hot replacement and makes no production performance promise.
