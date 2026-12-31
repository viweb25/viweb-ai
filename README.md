# VI WebSync business backend

This repository runs the business API, identity, workspace services and workers.
The database and inference repositories provide the other Compose images.

From the backend repository on the AI server, build the matching sibling releases.
The `yolo` target supplies the dependencies and starter weights for Hugging Face
RT-DETR and YOLO training and inference. Rebuild the database migration and
inference images with the matching backend release before deploying.

```bash
docker build -t vi-websync/db:staging ../viweb-db
docker build --target yolo -t vi-websync/inference:staging ../viweb-inference
```

You can also set `DB_MIGRATION_IMAGE` and `AI_RUNTIME_IMAGE` to matching
published images. Copy `.env.example` to `.env` and set the HTTPS hostnames,
gateway key and database credentials. The training worker uses `DATABASE_URL`
and needs read and update access to `training_jobs`.

```bash
docker compose up -d --build --wait
docker compose exec api python -m vi_api.infrastructure.identity.create_owner \
  --email owner@example.test --organisation "Staging Company"
```

Deploy the frontend from its own repository with the matching `Caddyfile`.
`APP_ORIGIN` must match the frontend's HTTPS origin, and both gateways need the
same `VI_GATEWAY_KEY`. The business API checks sessions, workspace membership
and the browser origin for state-changing workspace requests. PostgreSQL, Redis
and the inference API use private Docker networking.

The `inspection-images`, `training-runs` and `defect-models` volumes persist
uploaded photos, inspection images, checkpoints and taught references. Back
them up with PostgreSQL when moving or restoring the deployment.

## Account signup and camera inspections

Users can create an account with a workspace name, email, and password. Each
registration creates a new workspace and its owner.

For a standalone Quick check model, put the trained `best.zip` or `best.pt` in a
directory readable by container UID 10001. Set `YOLO_MODEL_DIR` to that host
directory and `VI_DETECTION_WEIGHTS` to `/models/best.zip` or `/models/best.pt`
in the backend `.env`. Restart inference after replacing standalone weights.
Use the `vision` Compose profile with the configured Ollama model for Qwen.
Both gateways route JPEGs through the business API, which checks the session and origin
before forwarding them to private inference.

## Panel registration

Requires the sibling database migration `0021`. The authenticated workspace
endpoint `/api/v1/organisations/{org_id}/panels` lists templates. Editors POST a
JPEG (up to 5 MiB) to `/{panel_id}/photos` and use the returned digest for the
overview or a zone close-up. PUT `/{panel_id}` saves a complete template with
version 0 on creation or the latest server version on edit. Conflicts return
409. GET `/{panel_id}` loads the document, and GET `/{panel_id}/photos/{digest}`
serves only photos referenced by the saved document.

The design revision is a label. The numeric version prevents stale writes.
Zones use normalized top-left x, y, width (w) and height (h) and unique names.
Images use the existing workspace storage limit and training image volume,
under `<org_id>/panels/<panel_id>/`. Unreferenced uploads remain on disk and
count toward the quota. Back up the image volume together with PostgreSQL.

Each zone accepts up to 200 component boxes (4,000 per panel). A box stores
its UUID, name, normalized rectangle, integer quantity (1–999) and required
flag. Its reference is the zone close-up if present, otherwise the corresponding
overview crop. Existing templates load with empty component lists. The editor
POSTs a JPEG to `/api/v1/organisations/{org_id}/panels/part-suggestions` for
temporary proposals. Only reviewed boxes are included in the panel PUT.

### Panel inspections

POST a serial number as JSON to `/{panel_id}/scans` to start an inspection.
GET the same path for the latest 100 sessions. Under `/{panel_id}/scans/{scan_id}`,
POST JPEGs to `/frames`, optionally with `?retake={zone_id}` to replace one
result. Unrecognized frames return guidance and leave coverage unchanged.
POST `/finish` to lock the decision. GET the session and its `/photos/{digest}`
for the report and evidence. A concurrent change returns HTTP 409.

Engineers can resolve `REVIEW` results without changing the automated result. See
[the review API](docs/panel-review-api.md).

Mount the shared image volume read-only in inference so that the API training
image directory is visible at `/var/lib/viweb-panel-images/training`. The private
`/api/v1/panel-scan` endpoint aligns each frame against the saved reference
images and checks required boxes on CPU.

Each zone can store an optional `training` object with a training dataset UUID
in `dataset`, a completed job UUID in `job` (null for reference only) and
`confidence` from 0.01 to 1 (default 0.5). GET `/training-links/{dataset_id}`
under the panels endpoint lists linked zones in the current workspace.
The server checks workspace ownership, the checkpoint and required class names
when saving a model and starting an inspection. Quick demo models are ineligible.
Existing templates remain valid without a migration.

The scan snapshot pins the model and confidence per zone. The API sends the
aligned evidence JPEG to the existing trained model preview endpoint. Run the
inference service with detector dependencies and the shared training runs
volume. A detector outage leaves the zone unrecorded for retry. Reports retain
the normalized detections and reference status even if the project is later
archived.

Archiving a project returns HTTP 409 while a panel links to it or an unfinished
scan uses its model. Finish those scans and unlink the project before archiving.
