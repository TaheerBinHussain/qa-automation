# Deploying the platform on a server

The platform runs as a set of Docker containers:
- the API, which also hosts Record login's browser;
- the worker, which runs discovery, test generation and test runs in real browsers;
- the scheduler;
- the dashboard;
- PostgreSQL, Redis and an S3-compatible file store;
- a daily database backup.

## 1. Server

- **OS and software:** Linux (Ubuntu 22.04/24.04 or similar), Docker Engine and the Docker Compose plugin.
- **Size:** at least 4 CPU cores, 8 GB RAM (16 GB if several runs will overlap) and 50 GB of disk. Browsers,
  screenshots, videos and reports grow with use; retention is set per organisation (default 90 days).
- **Outbound access:** the sites you will test, and `api.openai.com` (or your OpenAI-compatible endpoint).
- **Inbound access:** only HTTPS, through a reverse proxy (section 4).

## 2. Install

```bash
git clone <your repository> qa-platform && cd qa-platform
cp .env.example .env
```

Edit `.env`. Never commit it:

| Setting | Value |
|---|---|
| `SECRET_KEY` | `python3 -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `ENCRYPTION_KEY` | `python3 -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`. It encrypts stored passwords and recorded logins, so **keep a copy somewhere safe**: without it, backups can be restored but credentials cannot be read |
| `POSTGRES_PASSWORD`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | long random values |
| `ENVIRONMENT` | `production` (secure cookies, HSTS, strict webhook addresses) |
| `CORS_ORIGINS` | the dashboard's address, e.g. `https://qa.example.com` |
| `NEXT_PUBLIC_API_URL` | the API's public address, e.g. `https://qa.example.com/api/v1` |
| `ALLOW_PRIVATE_NETWORK_TARGETS` | `false` on a server, so tests can't be pointed at your internal network. Set `true` only on an isolated test machine |

Start everything:

```bash
docker compose up -d --build
docker compose ps        # every service "running"; postgres "healthy"
curl -s http://localhost:8000/health   # {"status":"ok"}
```

The database schema is created and upgraded automatically when the API starts.

## 3. The OpenAI key

In `.env`:

```
LLM_PROVIDER=openai
OPENAI_API_KEY=sk-...
LLM_MODEL=gpt-4o-mini
```

Then `docker compose up -d api worker scheduler`.
- **Where the key lives:** only in `.env`. It is never logged, stored in the database or shown in reports.
- **Without a key:** the platform runs rules-only. The rule-based tests and functional checks still run; guided
  exploration and AI analysis do not.
- **Spending limit:** each project has an AI spending limit per run (Settings, default $0.25), and the platform
  refuses calls that would pass it.
- **Measured cost (proof runs, October 2026):** about $0.004–0.013 per site for discovery analysis, guided
  exploration and run analysis together.

## 4. HTTPS

Put a reverse proxy in front: nginx, Caddy, or your load balancer. Route `/api/` to the API container (port 8000) and
everything else to the dashboard (port 3000), with a TLS certificate. Example for Caddy:

```
qa.example.com {
    handle /api/* { reverse_proxy localhost:8000 }
    handle       { reverse_proxy localhost:3000 }
}
```

The containers' ports should not be reachable from outside except through the proxy (firewall them, or bind them to
127.0.0.1 in `docker-compose.yml`).

**Sign-up is by invitation.** Only the very first account of an installation can sign up (it becomes the owner).
After that the sign-up page says "Sign-up is by invitation" and the API answers 403; new people are added by an admin
(section 5). To allow public sign-up again (each sign-up creates its own organisation), set `OPEN_SIGNUP=true` in
`.env` and restart the `api` container. Create the first account straight after installing, before the address is
shared.

## 5. User accounts

1. The first person opens the dashboard and **signs up**. That creates the organisation and makes them its **owner**.
2. To add colleagues, open **Organization** → **Members & roles**, enter the e-mail address and name, pick a role and
   click **Add member** (admins and owners only). A one-time password is shown once: pass it on safely. The new
   member signs in with it and replaces it under **Organization** → **My password** (current password, new password
   twice). Changing a password signs out that account's other sessions. Through the API:
   `POST /api/v1/auth/password` with `current_password` and `new_password` (not available to API keys).
   There is no "forgot password" e-mail: if a password is lost, an admin removes the member and adds them again.
   - **viewer:** sees projects and reports;
   - **editor:** sets up projects, records logins, runs tests;
   - **admin:** also loosens live-site safety settings, manages API keys and webhooks;
   - **owner:** everything.
3. A role can also be raised for one project only (project **Settings** → **Project access**).
4. For automation (CI/CD), create an **API key** under **Organization** → **API keys** with an expiry date, and
   revoke it when it is no longer needed.

## 6. Backups and restore

- **Automatic:** the `db-backup` service dumps the database once a day to `./backups/qa-daily-*.dump` and keeps 14
  days. Check that new files keep appearing.
- **Before maintenance or an upgrade:** `make backup` writes `backups/qa-manual-<date>.dump`.
- **Off the server:** copy `./backups` (and your `.env`, which holds `ENCRYPTION_KEY`) to separate storage regularly.
  A backup on the same disk does not survive the disk.
- **Files:** screenshots, videos and reports live in the object store's volume (`objectstore`). Back that volume up
  too if you need old evidence.

To restore a backup:

```bash
docker compose stop api worker scheduler
docker compose exec -T postgres pg_restore -U qa -d qa --clean --if-exists < backups/<file>.dump
docker compose start api worker scheduler
```

Restore into a running test copy first if you are not sure which backup you need.

## 7. Updating

```bash
make backup
git pull
docker compose build api worker scheduler frontend
docker compose up -d
```

Database changes are applied automatically when the API starts.

## 8. Health and logs

- `docker compose logs -f api worker`: errors and job progress.
- `http://<api>/metrics`: Prometheus metrics (requests, latency, jobs).
- Each run's report states what was and wasn't tested, and why.

## 9. Developers only: running the test suite

Run it only on a development machine, never on the production server. It uses its own database (`qa_test`, through a
role with no rights on the real one), and it must run from `backend/` in a single process: running two at once once
wiped a database.

```bash
make backup
cd backend && .venv/bin/python -m pytest -q -m "fixture_sites or not fixture_sites"
```
