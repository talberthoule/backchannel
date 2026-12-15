# Quickstart

## Desktop app (easiest)

Open the [download portal](https://downloads.backchannel.page/) and choose
the latest release for your platform. Public downloads require no account.
The [release archive](https://backchannel.page/releases/) lists the exact
files and setup notes for each version. Replace `vX.Y.Z` below with the
version you downloaded.

| Platform | Archive | Launch |
| --- | --- | --- |
| Windows x64 | `Backchannel-windows-x64-vX.Y.Z.zip` | Extract the whole folder and run `Backchannel.exe`. |
| macOS Apple Silicon | `Backchannel-macos-arm64-vX.Y.Z.zip` | Extract and open `Backchannel.app`. |
| Linux x64 | `Backchannel-linux-x64-vX.Y.Z.tar.gz` | Extract with `tar -xzf Backchannel-linux-x64-vX.Y.Z.tar.gz` and run `./Backchannel/Backchannel`. |

Windows and macOS builds are unsigned. Check the source and SHA-256
against the [public release metadata](https://downloads.backchannel.page/api/download/releases)
before opening. See the [code signing policy](https://backchannel.page/code-signing/).

The app runs from your system tray / menu bar and stores data per-user --
`%LOCALAPPDATA%\Backchannel` on Windows,
`~/Library/Application Support/Backchannel` on macOS,
`~/.local/share/backchannel` on Linux.

### Set up your first meeting

1. Open **Admin > Transcription & Audio**. Local Whisper Base is the
   keyless starting point on an untested machine. Allow time for a model
   download on first use. Set your meeting language and run the local fit
   test before choosing a larger [speech model](local-speech.md).
2. For insights or Ask, add a self-hosted text endpoint or a Google or
   OpenAI key in **Admin > Connections**. Choose models in **Agents**.
   Turn on **Privacy First** to restrict AI processing to local services.
3. Start a session, allow microphone access and start recording with the
   participants' consent. Open **Documents for Ask** during a call to add
   context. Wait for **Ready for Ask** before asking about a file. With
   Privacy First or PII Shield enabled, use a text, Markdown or DOCX file.

### Keeping the desktop app up to date

Recent desktop builds can update in place. "Check for updates" in
the tray menu (or Admin -> About) checks for a newer version; when one is
available, download it from the update card, completing the authorization
step in the secure downloads window if prompted. The updater verifies the package
against the Ed25519 keys shipped with the app. Installation waits until any active call, recording, or
post-processing has finished. The app then restarts into the new version,
keeping a backup and rolling back to the previous version automatically if
the new one fails to start.

## Prerequisites

- Docker with Docker Compose (the primary way to run the stack), or
  Node 24.x / Python 3.11+ / PostgreSQL 16 for local development
- [API keys](api-keys.md) are optional. Only the cloud providers you choose
  require credentials. A self-hosted text endpoint can power analysis.
- `ffmpeg` on `PATH` when running outside Docker, if you want compressed
  audio imports (MP3, M4A) or the browser-recorded voice profile and mic
  benchmark clips (WebM). Desktop releases after v0.3.1 bundle ffmpeg on
  Windows and Linux. The macOS desktop bundle still needs a system install.

If you choose a cloud model, configure its key in one of two places.

1. In the app: Admin -> Connections stores keys encrypted at rest
   (see [Configuration](configuration.md)) -- recommended.
2. Environment fallback: copy `.env.example` to `.env` and set
   `GEMINI_API_KEY` or `OPENAI_API_KEY` as needed.

## Docker Compose (primary)

```bash
git clone https://github.com/talberthoule/backchannel.git
cd backchannel
cp .env.example .env   # skip if .env already exists
docker compose up --build
```

- Frontend: http://localhost:3000
- Backend API: http://localhost:8001 (interactive OpenAPI docs at
  http://localhost:8001/docs)
- PostgreSQL 16 on host port 5432

The frontend nginx container proxies `/api` and `/ws` traffic from port 3000
to the backend. All three ports bind to loopback by default. For remote access
read the [deployment precautions](deployment.md#access-from-another-computer)
before changing the binding. The app has no login.

Stop the stack:

```bash
docker compose down        # keep data
docker compose down -v     # also delete the database and audio volumes
```

### GPU startup (Sortformer diarization)

Use the GPU override when running on a host with NVIDIA GPU support. It
builds the backend with GPU ONNX Runtime and reserves the GPU for the
backend container:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

See [Deployment](deployment.md) for build arguments and GPU validation.

On Windows with an AMD GPU (e.g. Radeon RX 9070 XT), Docker cannot use the
GPU; run the backend natively instead with
`.\backend\scripts\setup_windows_gpu.ps1` -- see
[AMD GPU on Windows](deployment.md#amd-gpu-on-windows-native-backend).

## Local development

Frontend:

```bash
cd frontend
npm install
npm run dev
```

The Vite dev server proxies `/api` and `/ws` to the backend (see
`frontend/vite.config.ts`).

Backend:

```bash
cd backend
pip install -r requirements.txt
python scripts/download_models.py   # fetches the VAD and speaker-embedding ONNX models
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

For local backend runs, set `DATABASE_URL` if your PostgreSQL host differs
from the default in `backend/app/config.py`.

## Database migrations

```bash
cd backend
alembic upgrade head
alembic downgrade -1
```

A fresh install creates its tables, repairs missing columns and adds indexes
on startup. On an empty database, `alembic upgrade head` also creates the
current schema and records the revision. On a versioned database it applies
the pending migrations. Back up the database before a downgrade. The app
restores missing indexes on its next startup.

## Tests and checks

Backend tests are stdlib `unittest` files:

```bash
cd backend
python -m unittest discover -s tests
```

Frontend behavior check is the typecheck build:

```bash
cd frontend
npm run build
```
