# VRC Rides Backend — Documentation

Welcome to the **VRCRides-Backend** documentation. Use this index to navigate architecture, technical details, and API design.

| Document | Description |
|----------|-------------|
| [Architecture overview](./architecture/overview.md) | System context, containers, domain model, key flows |
| [Tech stack & runtime](./technical/stack-and-runtime.md) | Python, Django, DB, Celery, env vars, deployment notes |
| [API surfaces](./technical/api-surfaces.md) | Routers, auth, webhooks, custom actions |
| [API design principles](./design/api-design-principles.md) | Auth patterns, idempotency, permissions, media |
| [Go-live / production (architect)](./architecture/go-live-production.md) | Security, health checks, ops, remaining risks |

Related project docs:

- Root [`README.md`](../README.md) — setup, env, CI, payments
- [`GO_LIVE_READINESS.md`](../GO_LIVE_READINESS.md) — launch checklist
