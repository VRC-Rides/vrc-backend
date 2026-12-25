# API: accounts, files, map search, push (feat/launch-complete)

All paths are under the API base URL. Web uses httpOnly cookies + `X-CSRFToken` on writes;
mobile uses `Authorization: Bearer <access>` (tokens from `/api/token/`).
Errors are JSON: `{"detail": "...", "code": "..."}` or field errors `{"field": ["..."]}`.

## Passwords
| Method | Path | Auth | Body | Response |
|---|---|---|---|---|
| POST | `/api/auth/password/forgot/` | none | `{email}` | 200 `{detail}` always (same text whether or not the email exists). 429 when rate limited. |
| POST | `/api/auth/password/reset/` | none | `{uid, token, new_password}` | 200 `{detail}`; 400 `{detail, code:"invalid_link"}` (used, expired or wrong) or `{new_password:[...]}` |
| POST | `/api/auth/password/change/` | signed in | `{current_password, new_password}` | 200 `{detail}`; web: new auth cookies set; Bearer clients: body also has `{access, refresh}` (store them; old tokens stop working). 400 `{current_password:[...]}` / `{new_password:[...]}` |

- Reset email links to `${FRONTEND_BASE_URL}/reset-password?uid=<uid>&token=<token>`; valid 1 hour, single use.
- A reset or change signs out every other session (web and mobile). A reset signs out all sessions.

## Email verification
| Method | Path | Auth | Body | Response |
|---|---|---|---|---|
| POST | `/api/auth/email/verify/` | none | `{token}` | 200 `{detail, email_verified:true}`; 400 `{detail, code:"invalid_link"}` |
| POST | `/api/auth/email/resend/` | signed in | `{}` | 200 `{detail}`; 429 when rate limited; 200 with `already_verified:true` if already verified |

- Verify link: `${FRONTEND_BASE_URL}/verify-email?token=<token>` (valid 3 days). Sent at sign-up.
- `GET /api/auth/me/` gains `email_verified` (bool) and `email_verification_deadline` (ISO datetime or null).
  `email_verification_deadline` is set only for accounts that existed before this change: they keep full
  access until then (30 days). New accounts must verify before the gated actions.
- Gated actions (booking, listing a car or a sale listing, making an offer, sending a message or starting
  a conversation) return **403 `{detail:"Verify your email address to continue.", code:"email_not_verified"}`**
  for unverified accounts. Browsing, signing in, viewing existing trips/messages never need it.

## Account deletion and data download
| Method | Path | Auth | Body | Response |
|---|---|---|---|---|
| GET | `/api/account/deletion-check/` | signed in | | 200 `{can_delete:bool, blockers:[{code, message}]}` |
| POST | `/api/account/delete/` | signed in | `{password, confirm:"DELETE"}` | 200 `{detail}` (cookies cleared; client must sign out); 400 `{password:[...]}`/`{confirm:[...]}`; 409 `{detail, code:"deletion_blocked", blockers:[...]}` |
| GET | `/api/account/export/` | signed in | | 200 JSON file (`Content-Disposition: attachment; filename="vrc-rides-my-data.json"`); 429 when rate limited |

Blocker codes: `open_trips`, `pending_payouts`, `open_claims`, `open_disputes`.

## Notification settings and push devices
| Method | Path | Auth | Body | Response |
|---|---|---|---|---|
| GET/PATCH | `/api/account/notification-settings/` | signed in | any of the booleans | `{push_booking_requests, push_booking_updates, push_messages, push_offers, push_trip_reminders}` (all default true) |
| POST | `/api/push/devices/` | signed in | `{token, platform:"ios"\|"android"}` (Expo push token `ExponentPushToken[...]`) | 201/200 `{token, platform}` |
| POST | `/api/push/devices/remove/` | signed in | `{token}` | 204 (call on sign-out) |

Push messages carry `data: {type, url}` where `url` is an app path such as `/booking/123`,
`/messages/45`, `/listing/9`. Types: `booking_request`, `booking_update`, `message`, `offer`, `trip_reminder`.

## Map and distance search
- Cars (`GET /api/vehicles/` and detail) gain `approx_latitude`, `approx_longitude` (2 decimals, about 1 km;
  null if unknown). Exact address and pickup instructions stay private until a booking is confirmed (unchanged).
- Distance search on `GET /api/vehicles/`: `lat`, `lng`, `radius_km` (default 50, max 500). Results are
  sorted nearest first and carry `distance_km` (1 decimal). Cars without coordinates are left out of a
  distance search. `near=<city>` (optionally with `country`) geocodes server-side; 400 `{near:[...]}` if unknown.
- `GET /api/meta/map/` → `{provider: "mapbox"|"none"}` for information only; the web map uses its own
  public key (`NEXT_PUBLIC_MAPBOX_TOKEN`); with no key the web shows the list only.

## Files
- Car and sale photos: resized (longest side 2048 px), re-encoded, all metadata (including GPS) removed.
- Private files (licence, ID, insurance, claims, trip photos, sale paperwork): existing download endpoints keep
  the same paths and permission checks. With S3 storage they answer **302 to a short-lived signed URL**
  (default 5 minutes); with local storage they stream the file as before. Clients just follow the URL.
