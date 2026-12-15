# Deployment

The Backchannel app deploys as a self-hosted Docker Compose stack:
nginx-served frontend, FastAPI backend, and PostgreSQL. Anything that runs
Docker can host the app. The public documentation site is a separate
Cloudflare Worker with static assets, private D1 access records, and private R2
desktop releases.

## Services (`docker-compose.yml`)

| Service | Image/build | Ports | Notes |
| --- | --- | --- | --- |
| `db` | `postgres:16-alpine` | `127.0.0.1:5432:5432` | Credentials from `POSTGRES_*` (defaults `callhelper`/`changeme`/`callhelper`); healthcheck gates backend start; published on loopback only because the default password is public |
| `data-init` | `python:3.12-slim` | None | Checks ownership of the backend volume and exits before the API starts |
| `backend` | `./backend` Dockerfile | `127.0.0.1:8001:8000` | Reads `.env`; `DATABASE_URL` is composed from the `POSTGRES_*` values; runs `python scripts/start_backend.py`; published on loopback only because the API has no login |
| `frontend` | `./frontend` Dockerfile (Vite build + nginx) | `127.0.0.1:3000:8080` | Proxies `/api` and `/ws` to the backend |

Named volumes:

- `pgdata` -- PostgreSQL data
- `backend_data` -- mounted at `/app/data` (`DATA_DIR`): recorded call
  audio, locally downloaded ASR model weights, and the credentials master
  key. Back this volume up if recordings matter to you; losing
  `DATA_DIR/master.key` makes the stored provider credentials unreadable.

The backend service also mounts `./backend/app` read-only and
starts uvicorn with reload by default (`BACKEND_RELOAD=true`), so code edits
apply without rebuilding -- a development convenience to disable for
production-like deployments.

### Upgrading an existing Docker install

Finish any active calls. Back up PostgreSQL and the entire `backend_data`
volume together, including `master.key`. From the same Compose project and
with the same `.env`, run `docker compose up -d --build`. Avoid `down -v`,
which deletes the named volumes. The browser address stays
`http://localhost:3000`.

The API runs as UID 10001 and nginx as UID 101. Both drop all Linux
capabilities. A short-lived root container, `data-init`, has no network
and mounts only `backend_data`. It changes root-owned entries there to
10001:10001 without following symbolic links. It leaves file contents and
other owners alone. This lets the API reuse the original key, recordings
and model cache. With a custom bind mount, arrange equivalent permissions
on the host and check the mount path before starting the stack.

Use `docker compose ps -a` to check that `data-init` exited with code 0,
then open an existing recording and check provider settings. If ownership
migration fails, inspect `docker compose logs data-init` and fix the
volume permissions before retrying. Keep the key private and intact.

### Refreshing container image pins

The Compose file and both Dockerfiles pin the multi-platform image index.
For each upstream tag, run `docker buildx imagetools inspect <name>:<tag>`
and check that the index includes Linux amd64 and arm64. Review the
upstream changes and copy the top-level `Digest` into each matching
`@sha256:` reference. Update the Python image in both the backend
Dockerfile and `data-init`. Rebuild with `docker compose build --pull`
and run the Compose smoke workflow with disposable data. Check both a
fresh volume and a previous installation before rolling out the update.

### Access from another computer

All three ports bind to loopback by default. Recreate the frontend with
`docker compose up -d --build frontend` after upgrading an older stack.
Anyone who can reach nginx can also reach the API and live calls. Keep
the default and put an authenticated TLS proxy in front for remote access.

If a trusted network requires a direct connection, set
`BACKCHANNEL_FRONTEND_BIND` in `.env` to the specific LAN address of the
Docker host and restrict network access. This exposes the app without a
login. Keep the database and direct API on loopback. For a custom hostname,
set `BACKCHANNEL_ALLOWED_HOSTS` to that name and preserve the original Host
at the proxy. A browser using the same hostname needs no extra permission.
Only list a separate trusted browser client in `BACKCHANNEL_ALLOWED_ORIGINS`
with its exact scheme, hostname and port.

## Backend build arguments

Set via environment variables consumed in `docker-compose.yml`:

| Variable | Default | Effect |
| --- | --- | --- |
| `INSTALL_SORTFORMER` | `true` | Install PyTorch/NeMo dependencies for the Sortformer diarizer at build time |
| `PYTORCH_INDEX_URL` | `auto` | PyTorch wheel index. `auto` selects CUDA wheels only when an NVIDIA GPU is detected, and Docker builds never see a GPU, so images get CPU wheels unless you set this explicitly (e.g. `cu130`) |
| `ONNX_GPU` | `false` (set `true` by the GPU override) | Install GPU ONNX Runtime |

## Container sizing and call-start admission

The call-start capacity check
(`backend/app/services/capacity_admission.py`) budgets the audio and model
stack from the container's own limits: it reads the cgroup memory limit
(v2 `memory.max`, then v1 `memory.limit_in_bytes`), falls back to a
conservative 4096 MB when no limit is readable, and reserves 1.0 CPU core
for the event loop, WebSocket I/O, the database driver, and the OS. CPU and
memory limits on the backend container therefore directly shape the
call-start verdict: give it explicit, realistic limits so admission reasons
from real numbers rather than the fallback.

## GPU deployment (NVIDIA, Docker)

The GPU overlay reserves NVIDIA devices for the backend and includes
CUDA 13 and cuDNN 9 libraries for ONNX Runtime. Use a compatible NVIDIA
driver and configure GPU access for Docker. This adds a large download
to the first GPU build. The CPU image skips these libraries.

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

Validate that Docker can see the GPU independently of the app:

```bash
docker run --rm --gpus all nvidia/cuda:13.0.0-base-ubuntu24.04 nvidia-smi
```

Then check that ONNX can execute a model on the GPU. This runs synthetic
features through the bundled speaker model and counts convolution operations
on CUDA. It exits with an error on CPU fallback. No recording, API key or
model download is required for this check.

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml exec backend python scripts/check_onnx_gpu.py
```

The runtime check confirms CUDA is usable by compatible ONNX models.
The default speaker pipeline, Fluid Speech Pro and Nemotron Unified ASR
use CPU sessions. Sortformer uses PyTorch separately. Set
`PYTORCH_INDEX_URL=cu130` before building to use CUDA wheels for
Sortformer, then check the Admin panel's diarization diagnostics
(`GET /api/diagnostics/diarization`).

## AMD GPU on Windows (native backend)

Docker cannot pass an AMD GPU through to Linux containers on Windows (WSL2
exposes AMD GPUs only via a DirectX bridge that the standard ROCm stack does
not use), so `docker-compose up` always runs Sortformer on CPU on an AMD
machine. To use an AMD GPU, run the backend natively on Windows with AMD's
official PyTorch-on-Windows (ROCm) wheels.

Requirements:

- An RDNA4 (e.g. Radeon RX 9070 / 9070 XT) or other ROCm-on-Windows
  supported GPU -- see [AMD's Windows compatibility matrix](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/compatibility/compatibilityrad/windows/windows_compatibility.html)
- AMD Adrenalin driver 26.2.2 or newer
- Python 3.12 (AMD's wheels are cp312-only): `winget install Python.Python.3.12`

One-time setup, from the repo root in PowerShell:

```powershell
.\backend\scripts\setup_windows_gpu.ps1
```

The script creates `backend/.venv` on Python 3.12, installs backend
requirements, runs `scripts/install_sortformer.py` (which auto-detects the
AMD GPU and installs AMD's ROCm torch wheels from repo.radeon.com instead of
CPU wheels), downloads the ONNX models, and prints whether torch can see the
GPU.

To run the hybrid stack (Postgres in Docker, backend native, frontend via
the Vite dev server):

```powershell
.\backend\scripts\setup_windows_gpu.ps1 -Run   # starts db + backend on :8000
cd frontend; npm run dev                       # separate terminal
```

The compose frontend container cannot reach a native backend (its nginx
proxies to the `backend` container by name), so use the Vite dev frontend --
its proxy already targets a local backend on port 8000.

Once running, ROCm torch builds report through the `torch.cuda` API, so the
Admin panel's diarization card shows Device: CUDA with GPU accel:
ROCm (AMD). Run the Sortformer benchmark from that card to unlock Enhanced
mode.

## Frontend proxying (`frontend/nginx.conf`)

nginx serves the built SPA and proxies backend traffic so the browser only
needs port 3000:

- `location /api/` -> `http://backend:8000` with 1800s read/send timeouts
  (long imports and re-transcription runs)
- `location /ws/` -> `http://backend:8000` with HTTP/1.1 upgrade headers and
  an 86400s read timeout (all-day calls)
- `client_max_body_size 250M` to allow large audio imports
- SPA fallback: `try_files $uri $uri/ /index.html`

If you front the stack with another proxy, replicate the WebSocket upgrade
headers and generous timeouts for `/ws/`.

## Startup behavior

On startup the backend (`backend/app/main.py`):

1. Runs `Base.metadata.create_all()` so a fresh database works with no
   manual migration step
2. Runs `_add_missing_columns()` to patch older local databases with
   columns `create_all` will not add
3. Restores missing database indexes. PostgreSQL uses trigram indexes on
   searchable meeting text when available. If the extension is missing,
   startup attempts to install it in a new private schema. Without the
   extension or installation permission, search still works. No administrator
   grant is required for this fallback.
4. Seeds agent configurations (`backend/app/services/seed_agents.py`)

Alembic migrations exist under `backend/alembic/` for tracked schema
history (`alembic upgrade head`), but the startup patching is part of
current runtime behavior -- see [Quickstart](quickstart.md).

`backend/scripts/start_backend.py` is the container entrypoint; it launches
uvicorn (honoring `BACKEND_RELOAD`) after the database is reachable.

## Data locations

| Data | Location |
| --- | --- |
| Recorded call audio | `DATA_DIR/audio/<session_id>/segment_<n>.wav` |
| Local ASR model weights | `DATA_DIR/asr-models/` (downloaded on first use) |
| Credentials master key | `DATA_DIR/master.key` (unless `CREDENTIALS_MASTER_KEY` is set) |
| VAD / speaker-embedding models | `backend/models/*.onnx` (baked into the image / fetched by `scripts/download_models.py`) |

## Desktop deployment

The desktop bundle is the no-Docker deployment: a PyInstaller launcher runs
the same backend with an embedded per-user PostgreSQL and serves the built
frontend, keeping everything under a per-user data root
(`%LOCALAPPDATA%\Backchannel` on Windows,
`~/Library/Application Support/Backchannel` on macOS,
`~/.local/share/backchannel` on Linux). Update downloads and state live in
the data root's `updates/` directory; staged bundles sit next to the install
root so the final swap is a same-filesystem rename. `BACKCHANNEL_DESKTOP=1`
gates the desktop-only behavior: it enables `TrustedHostMiddleware`
(loopback hosts only) and activates the `/api/updates` routes, whose
mutating endpoints additionally require an `X-Backchannel-Instance` header
matching the launcher's `BACKCHANNEL_INSTANCE_TOKEN`
(`backend/app/routers/updates.py`).

## Cloudflare release-access deployment gate

The site Worker owns three separate boundaries: public interest capture,
Cloudflare Access-protected administration, and public desktop delivery.
Release listing and asset downloads are anonymous; recipient accounts remain
only to authorize the deployed desktop updater's grant flow. Run this
production gate in order and stop on any failed check.

### Admin identity and authorization migration cutover

The operator console has three strict ownership boundaries:

- Early access: request and consent review plus approve/reject only.
- Users: identity state, password reset, session sign-out, and revoke.
- Authorization: Latest and explicit-version grants only.

Authorization policy lives in `release_access_policies` plus
`release_account_versions`. The old `/api/admin/access/*` routes are removed
when the Worker and all admin assets deploy together.

Rehearse the guarded cutover in preview first: freeze approval, rejection,
password reset, session sign-out, revoke, and grant replacement; back up D1;
apply migration `0003_release_access_policies.sql`; require both parity queries
below to return zero; deploy the Worker and all admin assets together; unfreeze
mutations; then smoke test. Recipient reads and downloads remain available
during the mutation freeze. Repeat the same guarded sequence in production.

### 1. Freeze mutations, then export and back up production D1

Record the production admin-mutation freeze before taking the backup. Do not
approve or reject requests, reset passwords, sign out sessions, revoke users,
or replace grants until step 6 explicitly ends the freeze. Recipient reads and
downloads may continue.

From `docs-site/`, export the complete production database before applying any
migration:

```powershell
cd docs-site
$backupPath = $env:BACKCHANNEL_D1_BACKUP_PATH
if ([string]::IsNullOrWhiteSpace($backupPath) -or -not [IO.Path]::IsPathRooted($backupPath)) {
    throw 'BACKCHANNEL_D1_BACKUP_PATH must be an absolute path in approved encrypted storage outside the repository.'
}
$backupPath = [IO.Path]::GetFullPath($backupPath)
$repoRoot = (Resolve-Path ..).Path
if ($backupPath.StartsWith($repoRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'BACKCHANNEL_D1_BACKUP_PATH must be outside the repository.'
}
npx wrangler d1 export INTEREST_DB --remote --output="$backupPath"
```

Set `BACKCHANNEL_D1_BACKUP_PATH` to an operator-controlled absolute path in
approved encrypted storage before running the command. The export contains
personal and authentication data; never create it in the repository first.
Restrict it to the minimum operators and retain it through deployment
acceptance.

### 2. Apply migration 0003 and prove integrity and policy parity

Migration `0002_release_access.sql` remains the prerequisite release-account
schema. Exercise all pending migrations locally first:

```powershell
npx wrangler d1 migrations apply INTEREST_DB --local
npx wrangler d1 execute INTEREST_DB --local --command "PRAGMA foreign_key_check; PRAGMA integrity_check;"
```

Then, while the production mutation freeze remains active, apply and check
production:

```powershell
npx wrangler d1 migrations apply INTEREST_DB --remote
npx wrangler d1 execute INTEREST_DB --remote --command "PRAGMA foreign_key_check; PRAGMA integrity_check;"
```

Stop unless `foreign_key_check` returns no rows and `integrity_check` returns
exactly `ok`. Run these exact parity queries against the migrated database and
stop unless each count is zero:

```sql
SELECT count(*) AS missing_policies
FROM release_accounts a
LEFT JOIN release_access_policies p ON p.email = a.email
WHERE p.email IS NULL;

SELECT count(*) AS latest_mismatches
FROM release_accounts a
JOIN release_access_policies p ON p.email = a.email
WHERE p.include_latest <> a.include_latest;
```

D1 is authoritative for recipient accounts, password metadata, Latest policy,
explicit-version grants, sessions, and release-access events. Recipient
identity is unrelated to the local application PostgreSQL database.

### 3. Create and lock down private R2

Create the bucket once:

```powershell
npx wrangler r2 bucket create backchannel-desktop-releases
```

In the R2 dashboard, disable the bucket's `r2.dev` development URL and remove
or disable every bucket custom domain. Verify anonymous requests cannot reach
either path. The only delivery path is the authenticated Worker binding.

### 4. Bind R2 and configure Worker hosts

`docs-site/wrangler.jsonc` must bind bucket `backchannel-desktop-releases` as
`RELEASES`, include `downloads.backchannel.page` as a custom-domain route, and
keep both `workers_dev` and `preview_urls` false. The existing public and admin
custom domains remain. Confirm DNS and certificate activation before continuing.

### 5. Configure recipient abuse controls

Create a managed Turnstile widget for recipient login with exactly:

- hostname: `downloads.backchannel.page`
- action: `download_login`
- pre-clearance: disabled

Put its public site key in `site/downloads/index.html` and enter the secret
interactively:

```powershell
npx wrangler secret put TURNSTILE_SECRET
```

Create a Cloudflare rate-limit rule matching method `POST` and path
`/api/download/login` on `downloads.backchannel.page`. Rate limit before the
Worker executes, use an operator-approved low per-IP threshold, and return a
generic denial. Do not weaken the Worker's same-origin, body-size, generic
authentication, or exact Turnstile hostname/action checks.

### 6. Merge the control-plane branch and deploy Worker/assets together

Retain the public-interest Turnstile secret separately as
`TURNSTILE_SECRET_KEY`. Protect all of `admin.backchannel.page` with the
existing Cloudflare Access self-hosted application and one exact-email Allow
policy. Enter its values interactively:

```powershell
npx wrangler secret put TURNSTILE_SECRET_KEY
npx wrangler secret put ADMIN_EMAIL
npx wrangler secret put ACCESS_TEAM_DOMAIN
npx wrangler secret put ACCESS_AUD
npm run deploy
```

`npm run deploy` synchronizes and builds the site immediately before invoking
Wrangler. Never deploy a preexisting `dist-site` or invoke Wrangler directly
for production deployment. The Worker and complete admin shell (`admin.js`,
`admin-core.js`, `early-access.js`, `users.js`, and `authorization.js`) are one
cutover unit; never deploy either side separately.

Do not add a broad group/domain Include, Bypass, or Service Auth rule. The
Worker must independently validate the Access JWT signature, Cloudflare issuer,
configured audience, and exact case-insensitive `ADMIN_EMAIL`; missing or
invalid configuration fails closed.

Only after the atomic deployment succeeds may the recorded mutation freeze
end. Smoke test Early access approve/reject and the one-time credential, Users
password reset/session sign-out/revoke, and Authorization grant replacement
with test recipients. Then confirm recipient login, forced password change,
release visibility, revocation, session behavior, and downloads.

Signed-out and wrong-identity requests must not reach admin assets or APIs. The
admin surface must remain private and `Cache-Control: no-store`; never log
credentials, sessions, subscriber data, Access assertions, or R2 keys.

Rollback is unsafe after the first new policy mutation because the unused
legacy `release_accounts.include_latest` value may be stale. After that point,
recover with a forward fix or an explicit policy-to-legacy synchronization
before restoring the previous Worker. Keep the previous Worker available only
for rollback before the first new policy mutation.

Merge this rollout to `master` with a merge commit that preserves hold commit
`57fc8d991b8101a2db5889df16ce5a26078baff2`. Do not squash or rebase this
rollout. Push `master`, wait for the Site workflow to finish successfully, then
fetch the deployed branch and prove the hold is present:

```powershell
git fetch origin master
git merge-base --is-ancestor 57fc8d991b8101a2db5889df16ce5a26078baff2 origin/master
if ($LASTEXITCODE -ne 0) { throw 'The download-link hold is not an ancestor of origin/master.' }
```

Stop unless the Site workflow is green and `git merge-base --is-ancestor`
exits 0. Do not create or migrate any live R2 catalog object, benchmark PBKDF2,
or approve a recipient before both checks pass.

### 7. Configure an independent R2 writer

Create a bucket-scoped Cloudflare R2 API token with Object Read & Write
permission for `backchannel-desktop-releases`. Cloudflare exposes its
S3-compatible writer credentials as access-key and secret fields. Configure the
GitHub production environment with secrets `CLOUDFLARE_ACCOUNT_ID`,
`R2_ACCESS_KEY_ID`, and `R2_SECRET_ACCESS_KEY`, plus variable
`R2_RELEASES_BUCKET=backchannel-desktop-releases`. These credentials are
separate from the site deployment token; do not expand that token.

The checked-in `scripts/r2-object.mjs` client calls Cloudflare R2 directly and
is the only release object transport. `AWS4-HMAC-SHA256` and `x-amz-*` are the
protocol field names Cloudflare requires for its S3-compatible API; they are
not AWS credentials or services.

### 8. Seed and migrate the release catalog

Follow [Releasing](releasing.md) to migrate the historical catalog in version
order. Migrate `v0.1.0` once as the seed, verify its immutable manifest and
assets, and create the valid `releases/latest.json` pointer. Do not migrate the
seed version again. Continue with `v0.1.1`, `v0.2.0`, and `v0.2.1`, verifying
every immutable manifest and asset before advancing Latest. Confirm the
deployed admin `GET /api/admin/releases` response reports `available: true`.

### 9. Benchmark the real password work factor

On the deployed Worker plan, approve a disposable operator test recipient and
perform repeated real login attempts through the hostname-bound Turnstile flow.
Confirm Workers observability reports successful 600,000-iteration
PBKDF2-HMAC-SHA256 derivations within the plan's request CPU ceiling, including
unknown-account dummy derivation. If the ceiling is insufficient, upgrade the
Worker plan before enabling recipient accounts. Never lower the 600,000
iterations.

### 10. Accept accounts and downloads, then cut over customer links

Test approved, expired, revoked, Latest-only, and explicitly granted operator
accounts against the completed catalog. Confirm portal downloads match manifest
size and SHA-256 without GitHub cookies. After live Task 7 acceptance, make the
only link-cutover revision by reverting the exact hold commit:

```powershell
git revert 57fc8d991b8101a2db5889df16ce5a26078baff2
git push origin master
```

Do not hand-edit customer links or combine unrelated changes with the resulting
revert commit. The push automatically builds and deploys the restored portal
links and their exact site-test expectations; wait for the Site workflow before
declaring cutover complete.

Keep old private GitHub executable files for one full release cycle. Remove
those executable files only after R2 and portal acceptance for the following
release; keep all GitHub source tags and release notes.

## Interest-list operations

Public `POST /api/interest` remains Turnstile-protected and stores normalized
consent records in D1. Its widget remains restricted to hostname
`backchannel.page`, action `interest`, and no pre-clearance. There is no public
list or mutation route.

List consent records for an approved communication operation:

```powershell
npx wrangler d1 execute INTEREST_DB --remote --command "SELECT email, status, source, consent_at, invited_at, last_contacted_at FROM interest_subscribers ORDER BY created_at;"
```

Use parameterized statements in the authenticated D1 console to record an
invite or unsubscribe:

```sql
UPDATE interest_subscribers
SET status = 'invited', invited_at = datetime('now'), last_contacted_at = datetime('now')
WHERE email = ?;

UPDATE interest_subscribers
SET status = 'unsubscribed', last_contacted_at = datetime('now')
WHERE email = ?;
```

If a mailing sender is added later, it must provide unsubscribe handling and
write that state to D1 before another send. Export only the required consent
table directly to an operator-controlled absolute path in approved encrypted
storage, then delete it after the record-count check:

```powershell
$exportPath = $env:BACKCHANNEL_INTEREST_EXPORT_PATH
if ([string]::IsNullOrWhiteSpace($exportPath) -or -not [IO.Path]::IsPathRooted($exportPath)) {
    throw 'BACKCHANNEL_INTEREST_EXPORT_PATH must be an absolute path in approved encrypted storage outside the repository.'
}
$exportPath = [IO.Path]::GetFullPath($exportPath)
$repoRoot = (Resolve-Path ..).Path
if ($exportPath.StartsWith($repoRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'BACKCHANNEL_INTEREST_EXPORT_PATH must be outside the repository.'
}
npx wrangler d1 export backchannel-interest --remote --table=interest_subscribers --output="$exportPath"
```

Rotate either Turnstile secret by replacing only its encrypted Worker binding
and verifying a fresh production request; never print saved secrets into
source, logs, screenshots, or issue trackers.
