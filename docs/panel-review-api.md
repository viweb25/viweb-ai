# Resolving REVIEW results on panel inspections

This API lets an engineer record a decision on a result the inspection could not decide.
The automated result is never changed. The manual decision is stored next to it.

Requires database migration `0021`. Base path: `/api/v1/organisations/{org_id}/panels`.

## Rules

- Only the `owner` and `admin` roles can resolve. `operator` and `viewer` get 403.
- Only a result whose automated status is `REVIEW` can be resolved. An automated `FAIL`
  or `PASS` cannot.
- The inspection must be finished.
- A reason of 3 to 1000 characters is required, after trimming spaces.
- An area that was never photographed cannot be resolved. Inspect it again.
- A manual `PASS` can later be corrected to `FAIL`. A manual `FAIL` is final.
- Entries cannot be edited or deleted. The database rejects both.
- Resolving never changes the panel template, thresholds or reference photos, and does not
  count as the passing test needed to activate a panel.

## Record a decision

`POST /{panel_id}/scans/{scan_id}/resolutions`

Uses the session cookie and the same `Origin` check as other changes.

```json
{
  "zone_id": "0b0f8f0e-8a0c-4d0f-9a55-0d6f6f3f1c11",
  "component_id": "5b1c2a52-6f1e-4a43-8b0c-2d7d1f0e9a10",
  "disposition": "PASS",
  "reason": "Relay is correct. Glare on the cover."
}
```

`component_id` is the `id` of an entry in `results[zone_id].checks`. Leave it out, or send
`null`, only for an area with no required parts, where `checks` is empty.
`disposition` is `PASS` or `FAIL`. Unknown fields are rejected. The reviewer comes from the
session and cannot be sent.

Response `201`:

```json
{
  "id": 12,
  "zone_id": "0b0f8f0e-8a0c-4d0f-9a55-0d6f6f3f1c11",
  "component_id": "5b1c2a52-6f1e-4a43-8b0c-2d7d1f0e9a10",
  "original_status": "REVIEW",
  "original_result": {
    "id": "5b1c2a52-6f1e-4a43-8b0c-2d7d1f0e9a10",
    "status": "REVIEW",
    "reason": "Appearance differs. Check the part and lighting.",
    "image": "<sha256 of the evidence photo>",
    "captured": "2026-01-05T09:30:00+00:00"
  },
  "disposition": "PASS",
  "reason": "Relay is correct. Glare on the cover.",
  "final_decision": "PASS",
  "reviewer_id": "4f0c3f0a-54e1-4a53-8a55-3b6c1f0d7e21",
  "reviewer_name": "Example Engineer",
  "reviewer_role": "admin",
  "created_at": "2026-01-05T09:42:10+00:00"
}
```

`final_decision` is the decision for the whole inspection after this entry. It is

- `FAIL` if the automated decision was `FAIL` or any part was manually failed,
- `PASS` if every part in every area passed, automatically or manually,
- `REVIEW` otherwise.

| Status | Code | Meaning |
|---|---|---|
| 401 | | Not signed in |
| 403 | | Not an engineer, not a member of the workspace, or untrusted origin |
| 404 | `not_found` | Unknown inspection, area or part |
| 409 | `scan_unfinished` | Finish the inspection first |
| 409 | `not_reviewable` | The automated result is `PASS` or `FAIL` |
| 409 | `already_resolved` | Already passed manually, for example by someone else |
| 409 | `resolution_final` | Already failed manually |
| 422 | `area_not_scanned` | The area has no photo |
| 422 | `component_required` | The area has part results, so name one |
| 422 | | Missing reason or invalid field |

On 409, reload the inspection and show the recorded decision.

## Read the history

`GET /{panel_id}/scans/{scan_id}/resolutions` returns every entry, oldest first, in the same
form. Any member of the workspace can read it.

## Fields added to existing responses

- `GET /{panel_id}/scans/{scan_id}` and `POST .../finish`: `resolutions` (the history) and
  `final_decision` (`null` until finished).
- `GET /{panel_id}/scans`: `final_decision` on each row.

`decision` and `results` keep their meaning: they are the automated result. A screen or report
should show both when they differ, for example "PASS, confirmed by Example Engineer. Automated
result: REVIEW".
