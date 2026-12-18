# MSA IT Helpdesk

## Demo deployment (Ubuntu 24.04 VPS)

This demo runs the existing FastAPI Helpdesk and Live Request Trace dashboard together. It uses a persistent SQLite database and a temporary Cloudflare Quick Tunnel. The application listens only on `127.0.0.1:18765`.

### One-time setup

Extract this ZIP on the VPS, enter the extracted project directory, then run:

```bash
sudo bash setup-demo.sh
```

The setup script installs Python prerequisites and `cloudflared`, creates a virtual environment, generates a private JWT secret, creates/migrates the SQLite database, and seeds the default categories. It does not install or configure PostgreSQL, Nginx, Caddy, systemd services, or firewall rules. Existing services are left alone.

### Create the first administrator

Run as the `deploy` user:

```bash
cd /opt/msa-helpdesk-demo
./helpdesk-admin.sh
```

Create the admin account interactively. Do not put the password in a command or share it in chat.

### Start and stop

Run as the `deploy` user:

```bash
cd /opt/msa-helpdesk-demo
./helpdesk-on.sh
```

The script starts Uvicorn on `127.0.0.1:18765`, waits for the health endpoint, starts a Cloudflare Quick Tunnel, and prints the public `https://*.trycloudflare.com` URL. The dashboard is at `/trace.html` and requires an IT Support/Admin login.

To stop both processes:

```bash
./helpdesk-off.sh
```

The database and logs persist across stops. The Quick Tunnel URL is temporary and changes when a new tunnel is started. Anyone who has the URL can reach the public app, but Helpdesk authentication and role checks still apply. Do not use this Quick Tunnel setup for production or sensitive real user data.

### Data and logs

- SQLite database: `/var/lib/msa-helpdesk-demo/helpdesk.db`
- Application log: `/var/log/msa-helpdesk-demo/app.log`
- Cloudflare log: `/var/log/msa-helpdesk-demo/cloudflared.log`
- Private environment file: `/etc/msa-helpdesk-demo.env`

Do not delete the data directory if you need to preserve users and tickets. Back it up before replacing the VPS or project files.

## Live Request Trace dashboard

- URL: `/trace.html` (IT Support/Admin only).
- Dashboard transport: authenticated HTTP polling (`GET /api/v1/trace/events?after=<sequence>&limit=<limit>`), compatible with Cloudflare Quick Tunnels.
- The legacy SSE endpoint remains available, but the dashboard does not depend on it.
- The in-memory trace buffer is bounded (default 2000 events) and is lost on app restart. Run one Uvicorn process.
- Trace events do not include request bodies, passwords, tokens, cookies, CSRF values, ticket text, exception messages, or stack traces.

## Tests

With dependencies installed, run against a fresh SQLite database:

```bash
export DATABASE_URL=sqlite:////tmp/msa-helpdesk-test.db
export JWT_SECRET_KEY='replace-with-a-random-secret-at-least-32-characters'
python -m alembic upgrade head
python -m app.cli seed
python -m pytest -q
```

The `install-helpdesk.sh` file is the old domain/Nginx/systemd installer and is not used for this Quick Tunnel demo. **Do not run it on the existing VPS.** Use `setup-demo.sh` instead.
