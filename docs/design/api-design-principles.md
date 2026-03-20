# Backend — API Design Principles

This document captures **intentional patterns** in the VRC Rides API so new endpoints stay consistent.

## 1. Resource modeling

- Prefer **nouns** for router resources (`vehicles`, `bookings`, `payments`).
- Use **custom `@action`** on viewsets for sub-resources that don’t warrant a top-level router (e.g. `add_image`, `available_slots`).

## 2. Authentication

- **Default:** authenticated users (`IsAuthenticated`).
- **Public reads** where product requires it (e.g. vehicle list) are implemented via **custom permission classes** (e.g. `VehiclePublicReadWritePermission`, `IsAdminOrPublicReadOnly`).
- **Browser clients** should send cookies (`credentials: "include"`); **API clients** may use `Authorization: Bearer <access>`.

## 3. Authorization

- **Role** (`admin`, `customer`, `host_staff`) is the primary coarse filter.
- **Object-level** checks enforce org membership for hosts (vehicles, payments scoped by organization).
- **Admin / superuser** bypass where explicitly coded.

## 4. Idempotency (payments)

- **`POST /api/payments/`** accepts **`Idempotency-Key`** header.
- Server should treat duplicate keys as safe retries (implemented in payment service layer).
- Always return stable identifiers (`transaction_id`, payment `id`).

## 5. Webhooks

- Verify **provider signature** before mutating state.
- Persist **`PaymentWebhookEvent`** with unique `(provider, event_id)` to prevent replay.
- Respond quickly; offload heavy work to Celery if processing grows.

## 6. Dates & time zones

- Store datetimes in **UTC** (`USE_TZ=True`).
- Vehicle availability query params use **date** strings; server converts to aware datetimes for overlap logic.

## 7. Pagination & filtering

- `django-filter` is installed; add explicit `FilterSet`s per viewset as the API grows.
- If list endpoints grow large, enable **cursor or page pagination** globally or per viewset.

## 8. Errors

- Use DRF **`ValidationError`** / **`PermissionDenied`** with clear `detail` for clients.
- Avoid leaking internal stack traces in production (`DEBUG=False`).

## 9. File uploads

- Vehicle images: **multipart** to `add_image`; validate size/MIME in a future hardening pass.
- Production: virus scan + CDN + private buckets if needed.

## 10. Versioning (future)

- Options: URL prefix `/api/v1/`, or `Accept` header versioning.
- Until then, treat breaking changes with care and coordinate with the web app’s `API_BASE_URL` and client helpers.
