# Pickup times, availability, location and trip details (API contract)

All times are in the car's own time zone. Clients send local date + time; the server converts.

## Car (public car serializer, list and detail)

New fields:

| field | example | notes |
|---|---|---|
| `neighborhood` | `"Bay View"` | may be `""` |
| `area` | `{"lat": 43.01, "lng": -87.9, "radius_m": 1500, "exact": false}` | centre of the ZIP / postal area, never the street address. `exact: true` only when the owner chose to show a business address; then `lat/lng` are the real position and `radius_m` is 0 |
| `public_address` | `"123 Main St, Milwaukee, WI"` or `null` | only when the owner chose to show the exact address |
| `pickup_hours` | `{"start": "09:00", "end": "18:00"}` | owner's pickup and return hours (default 9 AM to 6 PM) |
| `turnaround_hours` | `2` | gap kept free between two trips (owner setting, default 2) |
| `distance_km` | `19.3` | only when the request has `lat` & `lng` (or `near`) |
| `distance_text` | `"12 miles from you"` / `"19 km from you"` | miles for US cars, km for Canadian cars |

List endpoints (`GET /api/vehicles/`, search) accept `lat`, `lng` (the person's position, 2 decimals are enough)
without a radius: every car gets `distance_km` / `distance_text`. `ordering=nearest` sorts nearest first.
`near=<ZIP, postal code or "City, ST">` still works and also gives distances. Cars without a position come last.

Owner-only fields (owner car serializer, `PATCH /api/vehicles/<id>/`): `pickup_hours_start` ("09:00"),
`pickup_hours_end` ("18:00"), `turnaround_hours` (0-24), `show_exact_address` (bool, default false),
`neighborhood`.

## Availability: `GET /api/vehicles/<id>/availability/?from=2027-06-01&to=2027-07-31`

```json
{
  "timezone": "America/Chicago", "timezone_label": "Central time",
  "pickup_hours": {"start": "09:00", "end": "18:00"}, "turnaround_hours": 2,
  "busy": [{"start": "2027-06-03T08:00:00-05:00", "end": "2027-06-06T12:00:00-05:00"}],
  "days": {"2027-06-04": "taken", "2027-06-03": "partial", "2027-06-06": "partial"}
}
```

`busy` already includes the turnaround gap before and after each trip, and owner blocks. A day not listed in
`days` is free. `taken` = no pickup or return possible that day; `partial` = some hours free (pick a time
outside `busy`). Range at most 180 days.

## Quote and checkout

`GET /api/bookings/quote/` and `GET /api/checkout/` accept, besides `start_date`/`end_date`:
`start_time=10:00&end_time=14:30` (local, 24-hour, 15-minute steps). Missing times default to 10:00 AM (or the
start of the car's pickup hours when 10:00 is outside them). Legacy ISO `start_at`/`end_at` skip the hour rules
(older apps); the turnaround gap and every other check still apply. `POST /api/bookings/` and `POST /api/guest/bookings/` take the same four fields.

Rules (400 with a plain message): times outside pickup hours; return not after pickup; overlap with `busy`.
Days: each started 24 hours counts as one day, measured on the local clock (clock changes never add a day).
The quote has `day_rule_text`: "Each started 24 hours counts as one day." and `days`.

When the chosen time is taken, checkout answers `200` with `available: false` and:

```json
"nearest": [
  {"start_date": "2027-06-01", "start_time": "10:00", "end_date": "2027-06-03", "end_time": "10:00",
   "text": "Jun 1 to Jun 3", "when": "before"},
  {"...": "...", "when": "after"}
],
"alternatives": [ { "...car card fields...", "distance_km": 8.1, "distance_text": "5 miles away", "total": "540.00" } ]
```

`nearest`: same length, the closest free window before and after (at most one each). `alternatives`: up to 6
other cars free for exactly these dates and times, nearest first. Both lists may be empty.

## Booking / guest trip

Booking detail (`GET /api/bookings/<id>/`, `GET /api/guest/trip/`) adds:

| field | when |
|---|---|
| `pickup` | `{"address", "map_url", "notes", "owner_name", "owner_phone"}` (plus the older `address_line`, `city`, `state`, `postal_code`, `instructions`) only while the booking is `confirmed` or `in_progress` (and to the owner always). Otherwise `null`. Never after cancelling. |
| `approved_by` | `"owner"` when an owner accepted, `"instant"` for instant-book cars, `null` before |
| `deposit_state` | `"none"`, `"will_hold"` (before pickup), `"held"`, `"released"` |
| `deposit_text` | plain sentence for the state, e.g. "We hold the $500 deposit on your card 24 hours before pickup and release it after the car is returned." / "No deposit is held." |
| `start_time_text`, `end_time_text` | "10:00 AM" |
