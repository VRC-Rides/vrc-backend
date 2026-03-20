# Backend — Tech Stack & Runtime

## Core stack

| Layer | Technology |
|-------|------------|
| Language | Python 3.13+ |
| Framework | Django 5.x |
| API | Django REST Framework |
| Auth | `djangorestframework-simplejwt` + custom cookie bridge |
| DB | PostgreSQL (`psycopg`) |
| Async tasks | Celery + Redis |
| Config | `python-dotenv` (`.env`) |
| HTTP / CORS | `django-cors-headers` |
| Filtering | `django-filter` |

## Project entrypoints

- **`manage.py`** — Django CLI
- **`vrcrides/settings.py`** — installed apps, DB, REST, JWT, cookies, CORS, Celery, media
- **`vrcrides/urls.py`** — admin, auth routes, JWT token URLs, webhooks, DRF router

## Environment variables (summary)

See repository **`.env.example`** for the canonical list. Highlights:

| Variable | Purpose |
|----------|---------|
| `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS` | Django core |
| `DB_*` | PostgreSQL connection |
| `STRIPE_*`, `RAZORPAY_*` | Payment gateways + webhook secrets |
| `CELERY_*`, `CELERY_TASK_ALWAYS_EAGER` | Worker behavior (eager = sync, good for tests) |
| `CORS_ALLOWED_ORIGINS` | Browser origins allowed with credentials |
| `ACCESS_COOKIE_NAME`, `REFRESH_COOKIE_NAME`, `COOKIE_*` | JWT cookie policy |
| `PLATFORM_COMMISSION_PERCENT` | Business rule for splits |

## Local development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py runserver
```

Optional Celery worker (see `Makefile`):

```bash
make worker
```

## CI (GitHub Actions)

Workflow: **`.github/workflows/ci.yml`**

- Postgres + Redis services
- `migrate`, `check`, `test payments`, coverage gate (80%)

## Production checklist (runtime)

1. `DEBUG=False`, strong `SECRET_KEY`
2. PostgreSQL with backups; connection pooling (e.g. PgBouncer) at scale
3. Redis for real Celery (`CELERY_TASK_ALWAYS_EAGER=False`)
4. HTTPS termination; `COOKIE_SECURE=True`
5. Media on object storage + CDN; do not rely on Django `static()` for user uploads in prod
6. Webhook endpoints publicly reachable with verified signatures only
