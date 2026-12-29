# HTTP API

Other applications can look up scanned codes and record intakes over HTTP. The
typical client is the backend of a phone app: it keeps the token, talks to Home
Assistant and passes the answers on.

All paths are below `/api/medreminder/v1`. Bodies and answers are JSON, times are
ISO 8601 with an offset.

## Access

Every request needs a Home Assistant access token:

```http
Authorization: Bearer <token>
```

Create a separate Home Assistant user for the client, without administrator
rights, sign in as that user and create a long-lived access token under
**Profile → Security**. Intakes recorded through the API are stored under that
user. The API cannot change medications, packages or plans.

Whoever holds the token can read all medications and intakes. A client with
several users has to decide itself who may see them.

## Overview

| Request | Purpose |
| --- | --- |
| `GET /` (without the slash: `/api/medreminder/v1`) | Check the address, token and integration |
| `POST /scan` | Say what a scanned code is; records nothing |
| `GET /intakes` | Open intakes, those closed today, upcoming ones |
| `POST /intakes/{id}/record` | Record a planned intake, completely or in part |
| `POST /intakes` | Record an unplanned intake |
| `POST /intakes/{id}/skip` | Skip an intake |
| `POST /intakes/{id}/snooze` | Remind later |
| `GET /medications` | Medications with their open packages |

## Repeating a request safely

`POST /intakes/{id}/record` and `POST /intakes` need a `request_id`: 8 to 64
letters, digits, `_` or `-`, for example a UUID. Create it once when the user
confirms the intake and send the same one again when no answer arrived. The
repetition returns the recorded intake and takes nothing from the stock a second
time. After a refusal nothing was recorded, so the same ID can be used again.

Skipping can be repeated as it is. Repeating a snooze counts the minutes from
the repetition.

When Home Assistant stays unreachable, tell the user that the intake was **not**
recorded. Do not record it later unnoticed: by then it may have been recorded
in Home Assistant already.

## Scan

```http
POST /api/medreminder/v1/scan
{"code": "medK7Q2M"}
```

`code` is the text of the code, unchanged:

- the printed codes of this integration, `med` and five characters, for an
  intake, a package or a medication
- the EAN, PZN or DataMatrix (GS1 and IFA) on the box, when that number is
  stored as the barcode of the medication or the printed code of a package

Keep the control characters of a DataMatrix. They separate its fields.

```json
{
  "kind": "package",
  "server_time": "2026-12-29T08:03:11.120000+01:00",
  "medication": {
    "id": "5f1c…", "name": "Example", "manufacturer": "", "strength": "10 mg",
    "form": "", "unit": "pieces", "stock": 34.0, "low_stock": false,
    "days_of_supply": 34.0, "scan_code": "medA2B3C", "packages": []
  },
  "package": {
    "id": "91ab…", "medication_id": "5f1c…", "nickname": "Clover",
    "lot_number": "A12", "expires_on": "2027-05-31",
    "remaining_quantity": 14.0, "scan_code": "medK7Q2M"
  },
  "printed": null,
  "open_intakes": [],
  "suggested_intake_id": null,
  "recent_intakes": [
    {
      "intake_id": "e81c…", "title": null, "unplanned": true,
      "status": "taken", "taken_dose": 1.0,
      "taken_at": "2026-12-29T07:45:00+01:00"
    }
  ],
  "next_intake": null
}
```

| Field | Meaning |
| --- | --- |
| `kind` | `intake`, `package` or `medication` |
| `medication` | The medication; `null` for `intake`, which may hold several |
| `package` | The scanned box, or `null` when the code does not name exactly one |
| `printed` | What the box says: `format`, `gtin`, `pzn`, `lot_number`, `expires_on`, `serial`; `null` for the printed codes of this integration |
| `open_intakes` | Open intakes this medication is still missing in. For `intake` it is the scanned one, even when it is closed |
| `suggested_intake_id` | The intake the scan most likely belongs to: the closest one that is due or due within an hour |
| `recent_intakes` | What was taken of this medication within the last 24 hours, newest first. Empty for `intake`. Since 0.12.0 |
| `next_intake` | The next planned intake that is not open yet |

Without a `suggested_intake_id`, taking the medication would be an unplanned
intake. Show `next_intake` before recording one, because the planned intake
still comes due later. Show `recent_intakes` as well: someone who got no answer
and scans again creates a new `request_id`, so only the user can tell whether
this is another dose or the same one.

Stock is always taken from the package that expires first. `take_from` in an
intake names it, so a client can point out that another box was scanned. For an
unplanned intake, use `packages` of the medication: since 0.12.0 they are listed
in the order their stock is used.

`unit` is free text. `pieces` is the default, and clients may translate it.

## Intakes

`GET /intakes` returns `server_time`, `open`, `closed_today` and `upcoming`. An
intake looks like this wherever it appears:

```json
{
  "id": "c07d…", "title": "Morning", "reason": "", "note": "",
  "status": "pending", "unplanned": false, "due": true,
  "scheduled_at": "2026-12-29T08:00:00+01:00",
  "snoozed_until": null, "taken_at": null, "scan_code": "medT4X8R",
  "items": [
    {
      "medication_id": "5f1c…", "name": "Example", "strength": "10 mg",
      "unit": "pieces", "planned_dose": 2.0, "taken_dose": 0,
      "remaining_dose": 2.0,
      "take_from": [
        {"package_id": "91ab…", "nickname": "Clover", "amount": 2.0}
      ]
    }
  ]
}
```

`status` is `pending`, `partial`, `taken`, `skipped` or `missed`. `due` is false
while an intake is snoozed. `title` is `null` for unplanned intakes, and `name`
is `null` when the medication was deleted since.

Entries of `upcoming` and `next_intake` are plans, not intakes yet, so they
cannot be recorded: `regimen_id`, `regimen_name`, `scheduled_at` and `items`
with `medication_id`, `medication_name` and `dose`.

## Recording

Everything that is still open in an intake:

```http
POST /api/medreminder/v1/intakes/c07d…/record
{"request_id": "0b9f3c1e-6a52-4e0c-9d0e-3f2a7c55d1aa"}
```

Only some of it. `doses` maps medication IDs to amounts; what is left stays open:

```json
{"request_id": "…", "doses": {"5f1c…": 1}}
```

An unplanned intake, `POST /intakes`. `taken_at` defaults to now and `note` may
be left out:

```json
{
  "request_id": "…",
  "items": [{"medication_id": "5f1c…", "dose": 1}],
  "taken_at": "2026-12-29T07:45:00+01:00",
  "note": "Headache"
}
```

`skip` takes no body, `snooze` takes `{"minutes": 30}` with 1 to 10080 minutes.
All of these answer with `{"intake": {…}}`.

## Refusals

```json
{"error": "not_enough_stock", "message": "Not enough stock for Example"}
```

Decide by `error`; `message` is English text for logs.

| Status | `error` | Meaning |
| --- | --- | --- |
| 400 | `invalid_request` | The body is not valid |
| 404 | `unknown_code` | The code belongs to no medication |
| 404 | `unknown_intake`, `unknown_medication` | No such record, or the medication is not part of the intake |
| 409 | `ambiguous_code` | The code is stored for several medications |
| 409 | `intake_closed` | Already taken, skipped or missed; load it again |
| 409 | `invalid_dose` | More than what is still open |
| 409 | `not_enough_stock` | The packages do not hold enough |
| 409 | `request_id_conflict` | The ID was used for another intake |
| 503 | `not_ready` | The integration is starting, reloading or not set up |

A `401` has no such body: the token is missing or invalid. A `404` without an
`error` means the integration is not installed or older than 0.11.0. Several
wrong tokens in a row can lead Home Assistant to ban the address of the client,
so do not retry a `401`. A banned address gets a `403` for every request until
the ban is removed in Home Assistant.
