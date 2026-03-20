# Go Live Readiness Checklist

This document tracks what is implemented and what to verify before going live.

## Admin

- [x] **Login** – Admin can sign in via `/api/auth/login/` (cookie-based).
- [x] **View host profiles (KYC)** – Admin can list all KYC profiles at `/api/kyc/` and in the UI at **Admin → Host approval (KYC)**.
- [x] **Approve / deny hosts** – Backend: `POST /api/kyc/{id}/approve/` and `POST /api/kyc/{id}/deny/`. Frontend: Admin KYC page with Approve/Deny buttons. Approving sets `user.is_kyc_verified` and `Organization.is_verified` for that user’s orgs.

## Host

- [x] **Sign up** – Host can register via `/api/auth/register/` with `role: host_staff` and optional `organization_name` (creates org).
- [x] **Sign in** – Same login as above; dashboard is role-gated.
- [x] **Add car details** – Host can create vehicles at **Host → My vehicles → Add vehicle** (organization, name, category, city, state, registration number, capacity, active).
- [x] **View listing** – **My vehicles** lists only vehicles belonging to the host’s organizations.
- [x] **Edit / update / delete** – Edit at `/host/vehicles/[id]/edit`; delete from the list (with confirmation). Backend: `PATCH /api/vehicles/{id}/`, `DELETE /api/vehicles/{id}/`.
- [x] **Vehicle images** – Implemented. `VehicleImage` model (vehicle FK, file upload, position). `GET /api/vehicles/` includes `images` (id, url, position). Host: `POST /api/vehicles/{id}/add_image/` (multipart), `POST /api/vehicles/{id}/images/{image_id}/remove/`. Frontend: host edit page has Images section; vehicle cards and detail show first image or placeholder.

## Customer / User

- [x] **Search and view cars** – Public vehicle list with optional city and date filters.
- [x] **Sign up / sign in** – Register and login; booking flow can require auth (confirm step creates booking, then payment).
- [x] **Booking flow** – Request → Confirm (creates booking) → Payment.
- [x] **Payment** – Payment page with **Pay now** calls `POST /api/payments/` with `booking_id` and `Idempotency-Key`; on success redirects to customer booking detail. Backend charges via Stripe/Razorpay (server-side PaymentIntent with `confirm=True`; ensure gateway keys and webhooks are set).
- [x] **Rental / insurance / compliance** – Backend has insurance and compliance models; frontend has no dedicated rental/insurance/compliance UI yet. Add as needed.
- [x] **Booking confirmation** – After payment, user is redirected to `/customer/bookings/{id}`.
- [x] **Unavailable dates → suggest alternatives** – Implemented. GET /api/vehicles/{id}/available_slots/. Frontend: Suggested periods on booking request.
- [x] **Past / future bookings** – Customer dashboard and bookings list show bookings; filter by status as needed.
- [x] **Transactions** – Payments are visible in booking context and via `GET /api/payments/` for the customer. Dedicated page at /customer/transactions.
- [x] **Payment options** – Backend supports Stripe and Razorpay; frontend uses single “Pay now” that triggers backend charge.

## Role gating and auth

- [x] **Dashboard by role** – Dashboard layout shows only the relevant nav (Customer, Host + My vehicles, Admin + Host approval) and redirects if the path doesn’t match the user’s role (e.g. customer on `/admin` → `/customer`).
- [x] **Protected routes** – Middleware redirects unauthenticated users from `/customer`, `/host`, `/admin` to login.

## Backend APIs added / updated

- `GET /api/organizations/` – List organizations (admin: all; host_staff: only orgs they belong to). Used for host vehicle create/edit.
- `POST /api/kyc/{id}/approve/` – Approve KYC; sets user and org verified.
- `POST /api/kyc/{id}/deny/` – Deny KYC (rejected status).
- KYC serializer includes `user_email` for admin list.

## Frontend routes

- `/admin/kyc` – Admin host approval (KYC) page.
- `/host/vehicles` – Host vehicle list.
- `/host/vehicles/new` – Create vehicle.
- `/host/vehicles/[id]/edit` – Edit vehicle.
- `/booking/payment?bookingId=...` – Payment step with **Pay now** (creates payment via API).
- `/customer/transactions` – My transactions (payment history).

## Before go-live

1. **Environment** – Set production `SECRET_KEY`, `DEBUG=False`, `ALLOWED_HOSTS`, DB, Redis, Stripe/Razorpay keys and webhook secrets, `COOKIE_SECURE=True`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS` (HTTPS frontend origins). See `.env.example` for TLS/HSTS toggles.
2. **Health checks** – Point load balancers or orchestrators at `GET /health/live/` (liveness) and `GET /health/ready/` (readiness + DB).
3. **Stripe / Razorpay** – Ensure live (or test) keys and webhooks point to this backend; test payment flow end-to-end.
4. **KYC** – If hosts must submit KYC before listing, add host-side KYC submit flow and ensure admins use the KYC approval page.
5. **Vehicle images** – Implemented; add upload size/MIME limits and production object storage before scale.
6. Suggest available dates and My transactions – Implemented.
7. **Architect review** – Full production checklist: [docs/architecture/go-live-production.md](docs/architecture/go-live-production.md).

## Architect / production checklist (summary)

| Area | Status |
|------|--------|
| Feature flows (admin / host / customer) | Covered above |
| `DEBUG=False` + strong `SECRET_KEY` | Required; default key blocked at startup when `DEBUG=False` |
| HTTPS cookies + CORS + CSRF trusted origins | Configure in prod |
| Celery not eager + Redis | Required for reliable async work |
| Media on object storage | Recommended for prod |
| Rate limiting / WAF | Recommended |
| Backups & monitoring | Ops responsibility |
| Silent JWT refresh (web) | Implemented in frontend `api.ts` |
