# DailyDrop 🛒 — Full-Stack Quick-Commerce Web Application

[![CI Pipeline](https://github.com/Spidey173/Dailydrop/actions/workflows/ci.yml/badge.svg)](https://github.com/Spidey173/Dailydrop/actions)
[![Backend](https://img.shields.io/badge/Python%203.11-Flask%203-blue?style=flat-square&logo=python)](app.py)
[![Database](https://img.shields.io/badge/PostgreSQL-16-336791?style=flat-square&logo=postgresql&logoColor=white)](core/database.py)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?style=flat-square&logo=docker&logoColor=white)](docker-compose.yml)
[![License](https://img.shields.io/badge/License-MIT-lightgrey?style=flat-square)](LICENSE)

**DailyDrop** is a full-stack quick-commerce web application built with Python, Flask, PostgreSQL 16, and Redis. It simulates a 10-minute grocery and daily-essentials delivery platform featuring a customer storefront, Razorpay checkout, inventory management, and an admin analytics dashboard. Runs locally via Docker Compose or a local Python environment.

---

## ✨ Features

- **User Authentication:** Secure registration, login, and session management for customers and admins.
- **Product Browsing & Categories:** Browse 241 seeded grocery items with category filtering and search (`/api/v1/products`).
- **Shopping Cart & Pricing:** Add/update items with server-side price calculation and delivery fee rules.
- **Order Placement & Tracking:** End-to-end checkout flow with order history and status progression.
- **Payment Integration:** Razorpay checkout with server-side signature verification and demo payment support.
- **Admin Dashboard & Inventory:** Manage catalog stock, track orders, and monitor delivery SLA metrics.
- **Business Analytics:** Built-in RFM customer segmentation, cohort retention, ABC inventory analysis, and market basket insights.

---

## 🛠️ Tech Stack

- **Backend:** Python 3.11 / 3.12, Flask 3, Gunicorn (Linux/macOS/Docker)
- **Database & Cache:** PostgreSQL 16 (Docker), Redis (cache, rate limiting, distributed stock locks, and RQ queue)
- **Frontend:** Jinja2 Templates, HTML5, CSS3, Vanilla JavaScript, Chart.js
- **Payments, Email & Background Jobs:** Razorpay API, RQ (Redis Queue), MailHog (local SMTP)
- **DevOps & Quality:** Docker, Docker Compose, GitHub Actions, Pytest, Testcontainers, Ruff, Black, Mypy, pip-audit

---

## 📸 Screenshots

| Storefront & Catalog | Admin Analytics Dashboard |
| :---: | :---: |
| ![Storefront](static/screenshots/storefront.webp) | ![Admin Dashboard](static/screenshots/admin-dashboard.png) |

---

## 🏗️ Architecture

```mermaid
flowchart LR
    Client["Browser / Client"] --> Web["app.py (Flask Blueprints)"]
    Web --> Services["services/ (Business Logic)"]
    Services --> Repos["repositories/ (SQL Queries)"]
    Services --> Redis["Redis (Cache, Locks & RQ Queue)"]
    Repos --> PG[("PostgreSQL 16")]
    PG -->|outbox_events| Relay["outbox_relay.py (Outbox Relay)"]
    Relay -->|Enqueue Tasks| Redis
    Redis --> Worker["worker.py (RQ Worker)"]
    Worker -->|SMTP :1025| MailHog["MailHog (Local SMTP & Web UI :8025)"]
```

- **`core/`:** Configuration (`config.py`), PostgreSQL connection pool (`database.py`), Flask extensions (`extensions.py`), and shared utilities (`utils.py`).
- **`blueprints/`:** HTTP route handlers (`main`, `auth`, `products`, `cart`, `admin`).
- **`services/` & `repositories/`:** Layered business logic and parameterized PostgreSQL access.
- **`outbox_relay.py` & `worker.py`:** `outbox_relay.py` polls PostgreSQL `outbox_events` (`FOR UPDATE SKIP LOCKED`) to handle `REFUND_REQUIRED` events and enqueue order confirmation / low-stock tasks into Redis RQ, while `worker.py` executes RQ jobs and sends confirmation emails via SMTP (MailHog locally).
- **API Endpoints:** Product catalog REST endpoint at `/api/v1/products` and health probe at `/healthz`.

---

## 🚀 Run Locally

### Option 1: Docker Compose (Recommended — Windows, macOS & Linux)
```bash
git clone https://github.com/Spidey173/Dailydrop.git
cd Dailydrop
cp .env.example .env      # Windows CMD: copy .env.example .env
docker compose up --build
```
**Local URLs & Ports:**
- **Storefront:** `http://localhost:5000`
- **Customer Login:** `http://localhost:5000/login`
- **Admin Portal:** `http://localhost:5000/admin_login`
- **Health Check:** `http://localhost:5000/healthz`
- **MailHog Web UI:** `http://localhost:8025` (local SMTP testing service on port `1025` that captures outgoing order confirmation emails for inspection without sending real mail)
- **PostgreSQL 16:** `localhost:5432` (`dailydrop` / `dailydrop_dev_password`)
- **Redis:** `localhost:6379`

### Option 2: Local Python Setup (Windows, macOS & Linux)
```bash
git clone https://github.com/Spidey173/Dailydrop.git
cd Dailydrop

# 1. Start PostgreSQL 16 & Redis locally (or via Docker: docker compose up -d postgres redis)
# If running local PostgreSQL, create the dailydrop role and database once:
psql -U postgres -c "CREATE USER dailydrop WITH PASSWORD 'dailydrop_dev_password';"
psql -U postgres -c "CREATE DATABASE dailydrop OWNER dailydrop;"

# 2. Create & activate virtual environment (Python 3.11 or 3.12; see .python-version)
# macOS / Linux:  python3 -m venv venv && source venv/bin/activate
# Windows (CMD):  py -3.12 -m venv venv && venv\Scripts\activate.bat
# Windows (PS):   py -3.12 -m venv venv; .\venv\Scripts\Activate.ps1

# 3. Install dependencies & configure env
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env      # Windows CMD: copy .env.example .env

# 4. Migrate, seed, and start server (inside the activated venv)
python -m migrations.runner
python seed.py
python app.py

# 5. (Optional, in separate terminals) Run the outbox relay and RQ worker for background email/outbox processing
python outbox_relay.py
python worker.py
```

When running outside Docker Compose, `outbox_relay.py` is needed whenever you want `outbox_events` rows (order confirmations, low-stock checks, and automated `REFUND_REQUIRED` events) to be polled from PostgreSQL and relayed asynchronously. It claims pending outbox rows, processes refunds idempotently, and enqueues email/stock jobs onto the Redis RQ queue for `worker.py` to execute and deliver over SMTP (e.g., to MailHog via `docker compose up -d mailhog` on `localhost:1025`).

> _On macOS/Linux, you can also use `make migrate`, `make seed`, `make run`, `make relay`, and `make worker`._

### Optional: Synthetic Analytics Demo Data
The app starts with only the seeded catalog and demo accounts. To populate deterministic synthetic orders for the SQL analytics suite (never run automatically at startup):
```bash
# Populate 1,500 synthetic users (@demo.dailydrop.local) and 6,025 orders (idempotent)
python3 analytics/generate_demo_data.py

# Run all 6 SQL analytics queries and regenerate analytics/ANALYSIS_RESULTS.md
python3 analytics/run_analytics.py

# Remove ONLY the marked @demo.dailydrop.local synthetic rows (preserves real/admin accounts)
python3 analytics/generate_demo_data.py --reset
```

### Environment Variables
See [`.env.example`](.env.example) for all supported keys:
- `DATABASE_URL` — PostgreSQL connection string
- `SECRET_KEY` — Flask session & CSRF secret
- `FLASK_ENV` — `development`, `testing`, or `production` (`docker-compose.yml` defaults to `development` for local dev/seeding; set `FLASK_ENV=production` explicitly in any production or non-local deploy config)
- `REDIS_URL` — Redis connection string (required in development and production)
- `SESSION_COOKIE_SECURE` — `false` by default for local HTTP
- `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` — Optional Razorpay API credentials
- `RAZORPAY_WEBHOOK_SECRET` — Required in production; must be distinct from `RAZORPAY_KEY_SECRET` (no fallback)
- `SMTP_HOST` — Outgoing SMTP server hostname (`localhost` in `.env.example`; `mailhog` in `docker-compose.yml`)
- `SMTP_PORT` — Outgoing SMTP server port (default `1025`)
- `SMTP_FROM` — Sender email address for order confirmations (default `orders@dailydrop.local`)
- `SMTP_USE_TLS` — Enable STARTTLS for SMTP connections (default `false`)
- `SMTP_USERNAME` / `SMTP_PASSWORD` — Optional SMTP authentication credentials (empty by default for local MailHog)
- `OUTBOX_POLL_INTERVAL_SECONDS` — Polling interval in seconds between outbox relay cycles when idle (default `2`)
- `OUTBOX_MAX_RETRIES` — Maximum failed relay attempts before an outbox event moves to `DEAD_LETTER` (default `5`)
- `OUTBOX_RETRY_BACKOFF_BASE_SECONDS` — Base delay in seconds for exponential retry backoff on failed outbox events (default `2`)

---

## 🧪 Testing, Linting & CI/CD

Run the full automated verification suite locally (requires Docker running for PostgreSQL 16 + Redis 7 Testcontainers):

```bash
# Install dev & test dependencies (includes pytest, testcontainers, ruff, black, mypy, pip-audit)
pip install -r requirements-dev.txt

# Run full Pytest suite (ephemeral PostgreSQL 16 + Redis 7 via Testcontainers)
pytest -q

# Run Pytest with enforced 67% coverage gate (matches CI)
pytest -v --cov --cov-report=term-missing --cov-fail-under=67

# Run JavaScript unit tests (CSRF fetch wrapper & payment verification state mapping)
node --test tests/js/*.test.mjs

# Run Ruff linter, Black formatter check, mypy type check, and dependency vulnerability audit
ruff check .
black --check .
mypy core/ services/ repositories/
pip-audit -r requirements.txt
```

You can also run the combined runner script (`./scripts/run_tests.sh`) or `make ci` (on macOS/Linux). Any failing check exits with a non-zero status code.

### CI/CD Workflow (`.github/workflows/ci.yml`)

GitHub Actions automatically runs on every push and pull request targeting `main` or `master` across a **Python 3.11 & 3.12** matrix (with `pip` caching and pinned Node.js 20):
1. `ruff check .` & `black --check .` (lint & formatting)
2. `mypy core/ services/ repositories/` (static type checking)
3. `pip-audit -r requirements.txt` (supply-chain CVE check)
4. `node --test tests/js/*.test.mjs` (frontend JS unit tests)
5. `pytest -v --cov --cov-report=term-missing --cov-fail-under=67` (full integration suite against real PostgreSQL 16 & Redis 7 Testcontainers)

---

## 🔑 Demo Credentials (LOCAL DEMO ONLY)

> **LOCAL DEMO ONLY:** These seeded demo accounts are strictly for local development and Docker Compose demos. Under `FLASK_ENV=production`, `seed.py` refuses hardcoded demo passwords and requires unique `ADMIN_INITIAL_PASSWORD` and `DEMO_USER_PASSWORD` environment variables.

| Role | Email | Password | Login Path |
| :--- | :--- | :--- | :--- |
| **Customer** | `demo_dailydrop@gmail.com` | `Demouser@123` | `/login` |
| **Admin** | `admin_dailydrop@gmail.com` | `Dailydrop@173` | `/admin_login` |

---

## 📁 Project Structure

```text
Dailydrop/
├── app.py                # Flask application factory & Gunicorn WSGI entry point
├── seed.py               # Idempotent database seeder (users & catalog products)
├── tasks.py              # RQ asynchronous background task definitions
├── worker.py             # RQ background worker (consumes tasks & sends SMTP emails)
├── outbox_relay.py       # Transactional outbox relay process (polls PostgreSQL outbox_events)
├── core/                 # Config, database pool, cache codec, extensions, utilities
├── blueprints/           # Route controllers (auth, products, cart, wishlist, admin, main)
├── services/             # Business logic (checkout, webhooks, orders, delivery tracking, status, inventory, outbox, Redis)
├── repositories/         # Modular PostgreSQL data access & domain analytics queries (sales, customers, inventory)
├── migrations/           # Versioned SQL schema migrations & runner
├── seeds/                # Canonical 241-item catalog JSON (products.json)
├── dev_tools/            # Local traffic simulator for admin demo pulses
├── scripts/              # Helper scripts (run.sh, run_tests.sh)
├── analytics/            # Offline BI scripts, SQL queries, CSVs, notebook
├── static/ & templates/  # Frontend assets & Jinja2 HTML templates
├── tests/                # Automated Pytest suite (Run `pytest -q`)
├── docker-compose.yml    # Local PostgreSQL 16, Redis, MailHog, web, migrate, worker & relay stack
├── Makefile              # Common run, test, lint, format, and audit commands
└── pyproject.toml        # Project metadata, Ruff, Black, and coverage configuration
```

---

## 🛡️ Hardening & Engineering Notes

- **Transactional Outbox (`services/outbox_service.py`, `outbox_relay.py`):** Order and payment events are written to `outbox_events` in the same PostgreSQL transaction as the domain write. `outbox_relay.py` claims pending rows with `FOR UPDATE SKIP LOCKED`, transitions them to `IN_PROGRESS`, reclaims stale claims older than 10 minutes, applies exponential backoff + `DEAD_LETTER` routing, and dispatches jobs to the RQ worker (`worker.py`). Post-payment fulfillment failures atomically record `REFUND_REQUIRED` outbox events.
- **Modular Order & Delivery Services (`services/order_service.py`, `services/delivery_tracking_service.py`, `services/order_status_service.py`):** Separates checkout orchestration, deterministic 10-minute delivery tracking, and `FOR UPDATE`-locked order state transitions with backward-compatible `OrderService` facades.
- **Deadlock-Free Inventory Reservation (`services/inventory_reservation_service.py`):** Multi-item checkouts sort product IDs deterministically before locking to prevent deadlocks, run a Redis Lua script for sub-millisecond fast-reject, and enforce PostgreSQL as the source of truth via atomic `UPDATE products SET stock = stock - %s WHERE product_id = %s AND stock >= %s` guards with compensating Redis rollbacks and active stock reconciliation.
- **Idempotent Payments & Webhook Disconnect Recovery (`services/checkout_service.py`, `services/webhook_service.py`, `services/payment_service.py`, `services/idempotency_service.py`):** Checkout totals are recalculated server-side with `Decimal` arithmetic; Razorpay checkout and webhook signatures are verified with constant-time HMAC-SHA256 (`hmac.compare_digest`) without logging signature values. Pending orders are staged in `pending_orders` so server webhooks idempotently recover orders if a browser disconnects after payment.
- **Security Headers & Auth Hardening (`app.py`, `blueprints/auth.py`, `core/utils.py`):** Responses set `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Strict-Transport-Security` outside debug/testing. `/login` and `/admin_login` are rate-limited to `10 per minute` (`/signup` to `5 per minute`), and registration requires 8+ character passwords containing at least one letter and one digit.
- **Request-ID & Structured JSON Logging (`app.py`, `core/utils.py`, `worker.py`):** Incoming `X-Request-ID` headers matching `^[A-Za-z0-9._-]{1,64}$` are echoed back; otherwise a UUID4 is generated and stored on `flask.g`. Production logs emit single-line stdlib JSON (`timestamp`, `level`, `logger`, `message`, `request_id`) with regex redaction for secrets, signatures, and card numbers, and safely fall back to `request_id: "-"` in background workers without a request context.
- **Shared Redis Analytics Cache (`services/order_service.py`, `repositories/analytics_repository.py`, `core/config.py`):** Admin analytics and customer audiences use namespaced Redis keys (`analytics:*`) with a configurable `ANALYTICS_CACHE_TTL` (default 120s), explicit JSON encoding/decoding for `Decimal`, `datetime`, `date`, and `tuple` values, cache invalidation on order writes, and warning-logged fallback when Redis is unavailable or returns corrupt data.

### Health Check & Observability (`/healthz`, `/api/v1/health`)

`blueprints/main.py` exposes live readiness & observability across every tier (returning HTTP `200` when critical dependencies are connected, or HTTP `503` when PostgreSQL or Redis is degraded):
- **Application & Database (`components.database`):** Live PostgreSQL `SELECT 1` probe with round-trip latency (`latency_ms`).
- **Redis (`components.redis`):** Active `PING` check with latency (`connected`, `degraded`, or `error`).
- **RQ Worker Liveness (`components.worker.rq`):** Queries active workers via `rq.Worker.all(connection=raw_redis_client)` (`active`, `no_active_workers`, `unavailable`, or `error`) without crashing the health endpoint if inspection fails.
- **Outbox Processing (`components.worker.outbox`):** Aggregates live `outbox_events` counts (`pending`, `in_progress`, `dead_letter`) and marks outbox status `degraded` if any events have entered `DEAD_LETTER`.

### Image Storage Architecture & Production Migration Strategy

In `services/image_service.py` (`process_and_persist_image`), uploaded product images are validated by extension, MIME type, byte size (5 MB limit), and Pillow structural verification (`Image.open(...).verify()`), EXIF-transposed, resized to `<= 600x600`, encoded to WebP, and persisted as `data:image/webp;base64,...` data URLs in PostgreSQL `products.image_path` (alongside an optional UUID-sanitized disk backup in `static/uploads/`).

- **Why this choice for local demo:** Storing self-contained Base64 WebP Data URLs keeps the Docker Compose stack zero-dependency (no external object-storage credentials or volume sync needed across containers or ephemeral database resets).
- **Known Trade-offs:** Inline Base64 adds ~33% encoding overhead per asset, causing PostgreSQL row/TOAST bloat, larger `pg_dump` backups, higher DB I/O on catalog scans, and no standalone CDN edge caching for uploaded assets.
- **Production Migration Strategy:**
  1. Upload processed WebP assets to **Amazon S3** or **Cloudflare R2** using content-addressed or UUID object keys (`products/<uuid>.webp`).
  2. Store the immutable object key or CDN HTTPS URL in `products.image_path` instead of Base64 data URLs.
  3. Serve images via **CloudFront** or **Cloudflare CDN** with `Cache-Control: public, max-age=31536000, immutable` and Origin Access Control (private bucket, public read only through CDN).
  4. Enforce strict server-side/presigned upload MIME, dimension, and size policies before persisting object references.

### Known Limitations & Future Improvements

- **Admin Catalog Pagination:** `admin_orders` and `admin_inquiries` already use validated `limit`/`offset` pagination, whereas `admin_dashboard` currently loads the full 241-item catalog (`ProductService.get_products_by_category()`) for instant client-side filtering. If the catalog grows beyond ~1,000 SKUs, paginate the admin catalog tab similarly.
- **External Object Storage:** Migrate uploaded product images from PostgreSQL `TEXT` Data URLs to S3/R2 + CDN as outlined above.
- **Dead-Letter Replay UI:** Add an admin action to inspect and replay `DEAD_LETTER` rows in `outbox_events` after resolving downstream transient faults.

---

## 📄 License

This project is open-source under the [MIT License](LICENSE).
