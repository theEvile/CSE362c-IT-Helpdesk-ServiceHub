# Deployment update notes

This package is based on the latest `msa-helpdesk-project (1).zip` from the Library.

Kept unchanged as product features: Helpdesk UI/API, authentication, roles, ticket workflows, Live Request Trace dashboard, A-F request analysis, privacy filtering, and the legacy SSE route.

Changes for the VPS demo:
- Added authenticated, bounded HTTP polling at `/api/v1/trace/events`.
- Changed the existing dashboard browser client from EventSource/SSE to polling; the dashboard itself is retained.
- Added SQLite-backed persistent demo configuration.
- Added `setup-demo.sh`, `helpdesk-on.sh`, `helpdesk-off.sh`, and `helpdesk-admin.sh`.
- Quick Tunnel forwards to Uvicorn bound only to `127.0.0.1:18765`.
- Setup does not configure Caddy, Nginx, PostgreSQL, systemd, or firewall rules.
- Corrected the commit-hook test to expect `rolled_back` after the test's explicit rollback succeeds.

Validation performed in the build environment:
- Fresh SQLite Alembic migration: PASS.
- Category seed: PASS.
- Full pytest suite: 25 passed.
- Python compileall: PASS.
- JavaScript syntax check: PASS.
- Shell syntax checks: PASS.
- Uvicorn smoke test on `127.0.0.1:18765`: health endpoint returned `{"status":"ok"}`.
- Trace page access control and unauthenticated polling response: expected HTTP 401.

The VPS setup itself has not yet been run. First setup requires package downloads from Ubuntu and Cloudflare repositories. Quick Tunnels are temporary demo/testing URLs, not a production hosting arrangement.
