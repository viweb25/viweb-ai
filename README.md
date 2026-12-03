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
