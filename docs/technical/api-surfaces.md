# Backend — API Surfaces

All paths are relative to the API host (e.g. `https://api.example.com`). Router registration lives in **`vrcrides/urls.py`**.

## Operations (non-router)

| Method | Path | Notes |
|--------|------|--------|
| GET | `/health/live/` | Liveness — process responding |
| GET | `/health/ready/` | Readiness — database reachable (`503` if not) |

## Auth (non-router)

| Method | Path | Notes |
|--------|------|--------|
| POST | `/api/auth/login/` | Sets httpOnly JWT cookies |
| POST | `/api/auth/register/` | Host may create org + membership |
| POST | `/api/auth/refresh/` | Rotates tokens via refresh cookie |
| POST | `/api/auth/logout/` | Clears cookies |
| GET | `/api/auth/me/` | Current user + org memberships |

**Legacy JWT (header-based):**

| Method | Path |
|--------|------|
| POST | `/api/token/` |
| POST | `/api/token/refresh/` |

## Webhooks (AllowAny + signature verification in view)

| Method | Path |
|--------|------|
| POST | `/api/webhooks/stripe/` |
| POST | `/api/webhooks/razorpay/` |

## DRF router (`/api/`)

| Resource | Prefix | Notes |
|----------|--------|--------|
| Users | `/api/users/` | Role-scoped user management |
| KYC | `/api/kyc/` | Admin-only; `approve` / `deny` actions |
| Organizations | `/api/organizations/` | Admin: all; host_staff: member orgs only |
| Vehicles | `/api/vehicles/` | Public read + host/admin writes; see custom actions below |
| Packages | `/api/packages/` | Catalog |
| Bookings | `/api/bookings/` | Customer/host/admin flows |
| Payments | `/api/payments/` | Create with `booking_id`; idempotency header |
| Deposits | `/api/deposits/` | Deposit model |
| Insurance | `/api/policies/`, `/api/claims/` | Insurance domain |
| Notifications | `/api/notifications/` | Tasks |
| Admin ops | `/api/analytics/`, `/api/audit-logs/` | Operational views |

## Vehicle custom actions

| Method | Path | Body |
|--------|------|------|
| POST | `/api/vehicles/{id}/add_image/` | `multipart/form-data`, field `image` |
| POST | `/api/vehicles/{id}/images/{image_id}/remove/` | — |
| GET | `/api/vehicles/{id}/available_slots/` | Query: `after`, `slot_days`, `limit` |

## KYC custom actions (admin)

| Method | Path |
|--------|------|
| POST | `/api/kyc/{id}/approve/` |
| POST | `/api/kyc/{id}/deny/` |

## Media (development)

When `DEBUG=True`, uploaded files are served under **`MEDIA_URL`** (default `media/`). In production, serve via reverse proxy or object storage.
