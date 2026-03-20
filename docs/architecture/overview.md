# Backend — Architecture Overview

This document describes how **VRCRides-Backend** is structured at a high level, derived from the codebase (`vrcrides/`, Django apps, URL routing).

## 1. System context

```mermaid
flowchart LR
    subgraph Clients
        B[Browser / Next.js]
        M[Mobile / future]
    end
    B --> API[Django REST API]
    M --> API
    API --> PG[(PostgreSQL)]
    API --> RD[(Redis)]
    API --> ST[Stripe]
    API --> RZ[Razorpay]
    ST -->|webhooks| API
    RZ -->|webhooks| API
```

- **Primary consumer today:** Next.js web app (`credentials: include` for cookie auth).
- **Data store:** PostgreSQL (all domain entities).
- **Async:** Celery + Redis (broker/result; configurable eager mode for local dev).
- **Payments:** Stripe + Razorpay; webhooks finalize state with replay protection.

## 2. Logical containers

| Container | Responsibility |
|-----------|----------------|
| **Django + DRF** | HTTP API, auth, permissions, serializers, business orchestration |
| **PostgreSQL** | Persistent models (users, orgs, vehicles, bookings, payments, insurance, …) |
| **Redis** | Celery broker/backend |
| **Media (dev)** | `MEDIA_ROOT` + `MEDIA_URL` served in `DEBUG` for uploads (e.g. vehicle images) |
| **External gateways** | Stripe / Razorpay charge + webhook verification |

## 3. Django apps (bounded contexts)

| App | Role |
|-----|------|
| `accounts` | Custom `User` (UUID, email, role, country), cookie auth views, registration |
| `organizations` | `Organization`, `OrganizationMember`; listing API for host orgs |
| `users` | `KYCProfile`; admin-only CRUD + approve/deny actions |
| `assets` | `Vehicle`, `VehicleImage`, `Package`; availability filtering + image upload actions |
| `bookings` | `Booking` lifecycle (created → confirmed → …) |
| `payments` | `Payment`, deposits, org payment settings, webhooks, idempotency |
| `insurance` | Policies and claims (API present; product depth varies) |
| `notifications` | Notification tasks |
| `adminops` | Analytics snapshots, audit logs |

## 4. Domain relationships (simplified)

```mermaid
erDiagram
    User ||--o{ OrganizationMember : has
    Organization ||--o{ OrganizationMember : has
    Organization ||--o{ Vehicle : owns
    Vehicle ||--o{ VehicleImage : has
    User ||--o{ Booking : creates
    Vehicle ||--o{ Booking : booked_in
    Package ||--o{ Booking : priced_by
    Booking ||--o{ Payment : charged_by
    Organization ||--o{ Payment : attributed
    User ||--o{ Payment : customer
```

## 5. Authentication architecture

- **SimpleJWT** issues access/refresh tokens.
- **Browser flow:** `CookieJWTAuthentication` reads JWT from the **httpOnly `access` cookie** when no `Authorization` header is sent.
- **Endpoints:** `/api/auth/login|register|refresh|logout|me/` plus legacy `/api/token/`.

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Django API
    C->>API: POST /api/auth/login/
    API-->>C: Set-Cookie access, refresh + JSON user
    C->>API: GET /api/... (Cookie: access)
    API->>API: CookieJWTAuthentication validates JWT
    API-->>C: Scoped response
```

## 6. Vehicle discovery & availability

- **List/filter:** `GET /api/vehicles/?city=&start_date=&end_date=`
- Vehicles overlapping **created** or **confirmed** bookings in the range are excluded from results.
- **Suggestions:** `GET /api/vehicles/{id}/available_slots/` returns non-overlapping date windows (configurable `slot_days`, `limit`).

## 7. Payment flow (conceptual)

1. Client creates **Booking** (customer-owned).
2. Client calls **`POST /api/payments/`** with `booking_id` and optional **`Idempotency-Key`**.
3. Service selects gateway (Stripe/Razorpay), records `Payment`, charges.
4. **Webhooks** update state; **`PaymentWebhookEvent`** deduplicates by `(provider, event_id)`.

## 8. Cross-cutting concerns

- **CORS:** `CORS_ALLOWED_ORIGINS` + `CORS_ALLOW_CREDENTIALS` for cookie auth from the web origin.
- **Default DRF permission:** `IsAuthenticated` unless a view explicitly allows anonymous access.
- **Production:** use HTTPS, `COOKIE_SECURE=True`, restrict origins, consider CSRF strategy for unsafe browser requests (documented in root README).

## 9. Extension points

- Add **OpenAPI schema** generation (e.g. `drf-spectacular`) for machine-readable contracts.
- Move **media** to S3/GCS in production; keep signed URLs for private assets if needed.
- Strengthen **middleware role gating** on the frontend with optional signed **role cookie** if edge validation is required.
