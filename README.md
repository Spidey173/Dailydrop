# DailyDrop — Asynchronous Quick-Commerce Backend (FastAPI)

DailyDrop is a full-stack quick-commerce grocery delivery platform built with **FastAPI**, **SQLAlchemy 2.0 (`AsyncSession` + `asyncpg`)**, **Alembic**, **Pydantic v2**, and **PostgreSQL 16**.

🔗 **[Live Storefront Demo](https://dailydrop-store.vercel.app/)** · **[Catalog & Login](https://dailydrop-store.vercel.app/login)**

---

## Architecture Overview

```text
app/
├── main.py                      # FastAPI app factory, lifespan, /health/*, OpenAPI
├── core/
│   ├── config.py                # Pydantic Settings (validated secrets, DB/JWT config)
│   ├── database.py              # Async SQLAlchemy 2.0 engine, pooled AsyncSession, get_db()
│   ├── security.py              # Argon2id password hashing, JWT access tokens, CSRF helpers
│   ├── exceptions.py            # Typed domain exceptions & unified JSON error envelope
│   ├── middleware.py            # Request ID propagation & defensive security headers/CSP
│   └── logging.py               # Structured JSON/text logging with request_id & secret redaction
├── models/                      # SQLAlchemy 2.0 ORM models (User, Product, Order, OrderItem, Wishlist...)
├── schemas/                     # Pydantic v2 strict request/response & pagination schemas
├── repositories/                # Async data-access layer (atomic SQL stock updates)
├── services/                    # Business logic (checkout, inventory, pricing, idempotency, analytics)
├── dependencies/                # OAuth2 Bearer + HttpOnly cookie auth, RBAC, in-memory rate limiting
├── api/v1/
│   ├── router.py                # Versioned /api/v1 router
│   └── endpoints/               # auth, users, products, cart, wishlist, checkout, orders, admin, analytics, contact
└── ui/routes.py                 # Jinja2 storefront & admin web UI routes
```

---

## Core Engineering Guarantees

- **Consistent JSON Error Contract**: Every `/api/v1/*` error returns:
  ```json
  {
    "error": {
      "code": "RESOURCE_NOT_FOUND",
      "message": "The requested resource was not found.",
      "request_id": "unique-request-id"
    }
  }
  ```
- **Zero-Oversell Inventory Concurrency**: Deadlock-free, sorted-product-ID PostgreSQL atomic `UPDATE products SET stock = stock - :qty WHERE product_id = :pid AND stock >= :qty RETURNING stock`.
- **Authoritative Server-Side Pricing**: All cart totals and order amounts are computed in `Decimal` from live database catalog prices — client-supplied prices are never trusted.
- **Checkout Idempotency**: `Idempotency-Key` support backed by PostgreSQL (`idempotency_keys` table) with in-transaction `COMPLETED` persistence and cross-user `409 Conflict` isolation.
- **Authentication & Authorization**: Signed JWT access tokens (algorithm allowlist), Argon2id password hashing with transparent parameter rehash upgrade, `require_admin` RBAC, sliding-window rate limiting, and HttpOnly cookies + CSRF protection for browser UI routes.

---

## API Documentation & Endpoints

Interactive documentation is served automatically:
- **Swagger UI**: `/docs`
- **ReDoc**: `/redoc`
- **OpenAPI Schema**: `/openapi.json`

### Key Endpoints

| Domain | Endpoints |
| :--- | :--- |
| **Auth** | `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/logout` |
| **Users** | `GET /api/v1/users/me`, `PATCH /api/v1/users/me` |
| **Catalog & Cart** | `GET /api/v1/products`, `GET /api/v1/products/{id}`, `POST /api/v1/cart/validate` |
| **Wishlist** | `GET /api/v1/wishlist`, `POST /api/v1/wishlist/toggle`, `POST /api/v1/wishlist/remove`, `DELETE /api/v1/wishlist/{product_id}` |
| **Checkout & Orders** | `POST /api/v1/checkout/cod`, `GET /api/v1/orders`, `GET /api/v1/orders/{id}`, `POST /api/v1/orders/{id}/cancel` |
| **Admin & Analytics** | `/api/v1/admin/products/*`, `/api/v1/admin/orders/*`, `/api/v1/admin/messages/*`, `GET /api/v1/analytics` |
| **Health** | `GET /health/live`, `GET /health/ready` |

---

## Local Development Setup

### Prerequisites
- Python 3.11+
- PostgreSQL 16+
- Node.js 20+ (for frontend JS tests)

### 1. Install Dependencies
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

### 2. Configure Environment
```bash
cp .env.example .env
# Edit .env with your DATABASE_URL, SECRET_KEY, and JWT_SECRET_KEY
```

### 3. Run Database Migrations & Seed Data
```bash
alembic upgrade head
ADMIN_INITIAL_EMAIL=admin@dailydrop.local ADMIN_INITIAL_PASSWORD='ChangeMeNow!123' python seed.py
```

### 4. Start the Application
```bash
# Development server (auto-reload)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# Production ASGI server
gunicorn app.main:app -k uvicorn.workers.UvicornWorker --workers 2 --bind 0.0.0.0:8000
```

---

## Docker Compose Deployment

```bash
cp .env.example .env
# Populate POSTGRES_PASSWORD, SECRET_KEY, JWT_SECRET_KEY in .env
docker compose up --build -d
```

The Compose stack runs `postgres` (PostgreSQL 16) and `api` (FastAPI via Gunicorn + UvicornWorker) with health checks and zero hardcoded credentials.

---

## Testing & Code Quality

```bash
# Run full async pytest suite with coverage gate (>= 80%)
TEST_DATABASE_URL="postgresql://localhost:5432/dailydrop_test" \
pytest --cov=app --cov-report=term-missing --cov-fail-under=80

# Run frontend JavaScript unit tests
node --test tests/js/*.test.mjs

# Linting, formatting, and static type checking
ruff check app/ tests/ seed.py
black --check app/ tests/ seed.py
mypy app/
```

Convenience shortcuts are also defined in the `Makefile` (`make dev`, `make migrate`, `make test`, `make lint`, `make typecheck`).
