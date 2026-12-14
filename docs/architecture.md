# Architecture

Backchannel is a React SPA, a FastAPI backend, and PostgreSQL -- deployed
either as the Docker Compose stack or as the desktop bundle, a PyInstaller
launcher with an embedded per-user PostgreSQL (see
[Quickstart](quickstart.md)) -- plus external AI providers (Google Gemini,
OpenAI) and local ONNX models for voice activity detection, speaker
embeddings, and optional local transcription and live captions.

A fresh install transcribes speech locally with Whisper Base. Interim
captions and text agents are separate choices. To analyze meetings on your
network, connect a self-hosted OpenAI-compatible server, select its models
for the agents you want and enable [Privacy First](configuration.md#privacy-first-local-only-mode).
Choose local captions or leave the audio gateway off.
[PII Shield](configuration.md#pii-shield-tokenized-personal-data) can mask recognized identifiers.
It does not remove speech from the recorded audio.

![Audio splits into optional live captions and speaker-attributed transcription. Configured agents and Ask use the saved transcript.](../architecture.svg)

## The live call path

1. **Capture** -- `frontend/src/hooks/useAudioCapture.ts` gets microphone
   audio via `getUserMedia` (and optionally tab/system audio via screen
   capture), converts it to PCM16 16 kHz mono chunks, and sends binary
   WebSocket frames with a 1-byte track prefix (`0x00` mic, `0x01` system).
2. **Ingest** -- `backend/app/ws/audio_handler.py` accepts
   `/ws/{session_id}`, opens a call segment, and fans the audio out to two
   paths: the interim audio gateway and the diarization pipeline. Mixed
   mic+system audio is also appended to a per-segment WAV recording.
3. **Diarize** -- `backend/app/services/speaker_diarizer.py` runs Silero VAD
   to find speech, then WeSpeaker ResNet152 speaker embeddings to assign an auto
   speaker ID (`auto_1`, `auto_2`, ...) to each segment. Auto IDs are mapped
   to database `Speaker` rows, creating "Participant N" rows when a new voice
   appears. In split-track calls, mic segments bind to the sole configured local
   user while system-audio segments retain normal remote diarization.
4. **Transcribe** -- `backend/app/services/local_transcriber.py` routes each
   segment to local ONNX, Google or OpenAI. The lightweight local path waits
   at least 950 ms for a pause. Stronger local models can keep a clear
   one-word reply. See [Audio Pipeline](audio-pipeline.md).
5. **Persist and publish** -- PII Shield, if enabled, replaces detected identifiers with tokens before transcript entries are saved to PostgreSQL and
   pushed to the browser as `transcript` WebSocket messages.
6. **Analyze** -- `backend/app/services/agents/orchestrator.py` feeds final
   transcript text into a shared in-memory buffer that the text agents read
   on their own schedules. Insights come back to the browser as `question`,
   `insight_updated`, `insight_elevated`, and `question_answered` messages.
   Live Ask can also use [document context](agents.md#ask-about-a-document-during-a-call)
   once a file is ready. The optional Transcript Refiner is off by default.
7. **Brief** -- End Call runs the meeting and discovery lenses, then an
   arbiter reconciles their drafts. End without briefing skips that work.
   You can request a briefing later. See [Agent System](agents.md).

## The interim audio gateway

When enabled, the gateway runs in parallel with the batch path. `backend/app/services/gemini_live.py` opens
a Gemini Live session as a silent listener (or
`backend/app/services/openai_realtime.py` when the audio gateway agent is
configured with an OpenAI model, or
`backend/app/services/local_live_captioner.py` -- an on-device Parakeet ONNX
captioner, no cloud -- when set to `local-parakeet-live` or `local-parakeet-v3-live`). The gateway
relays streaming interim transcription to the frontend as
`interim_transcript` messages, giving users live feedback seconds before the
diarized, speaker-attributed transcript lands.

The gateway is an audio relay only -- all analysis runs over the saved
transcript text, never over raw audio.

## Frontend structure

Main state lives in `frontend/src/App.tsx`, which switches between three
views:

- **PreCallView** -- session setup: speakers, directives, document upload,
  transcript/audio import, per-session agent selection
- **ActiveCallView** -- live call controls, transcript and interim transcript
  display, insights, Documents for Ask, the question and directive bar
- **PostCallView** -- review tabs for Briefing (the default), Insights,
  Transcript, Chat, Speakers, Documents, Directives, and Tokens; supports
  resume, export, delete, and speaker rename

Admin surfaces (routed through `ManagementView`): `AdminPanel` with tabs
Agents, Transcription & Audio, Privacy, Connections (provider keys and self-hosted
endpoints), and About (version and release notes), plus `OfferingsManager`
and `KnowledgeManager` for the offering catalog and knowledge sources.

Key hooks:

| Hook | Role |
| --- | --- |
| `useSession` | Loads session metadata, directives, documents, questions, call segments, speakers |
| `useWebSocket` | Manages `/ws/{session_id}` JSON and binary traffic |
| `useAudioCapture` | Mic/system capture, audio level, PCM16 conversion |

The frontend stores all insight item types in the `Question` shape for
historical reasons -- check `frontend/src/types/index.ts` before renaming
fields.

## Backend key files

| Area | File |
| --- | --- |
| FastAPI app, router registration, startup schema patching | `backend/app/main.py` |
| WebSocket live-call layer (entry point; the layer is five files: handler plus `audio_messages.py`, `audio_pipeline.py`, `audio_runtime.py`, `audio_persistence.py`) | `backend/app/ws/audio_handler.py` |
| SQLAlchemy models | `backend/app/models.py` |
| Pydantic schemas | `backend/app/schemas.py` |
| Settings and model registry | `backend/app/config.py` |
| Diarization | `backend/app/services/speaker_diarizer.py` |
| Batch transcription | `backend/app/services/batch_transcriber.py` |
| Transcriber routing (local, Google or OpenAI) | `backend/app/services/local_transcriber.py` |
| Gemini Live gateway | `backend/app/services/gemini_live.py` |
| OpenAI Realtime gateway | `backend/app/services/openai_realtime.py` |
| On-device live captioner | `backend/app/services/local_live_captioner.py` |
| Provider-routed text LLM calls | `backend/app/services/llm.py` |
| Self-hosted endpoint storage and model projection | `backend/app/services/custom_endpoints.py` |
| Privacy First admission | `backend/app/services/privacy.py` |
| Local model fit test | `backend/app/services/local_fit.py` |
| Call-start capacity admission | `backend/app/services/capacity_admission.py` |
| Desktop update service | `backend/app/services/update_service.py` |
| Token usage persistence and aggregation | `backend/app/services/token_usage.py` |
| Post-call briefing synthesis | `backend/app/services/briefing_synthesis.py` |
| Agent orchestrator | `backend/app/services/agents/orchestrator.py` |
| Per-segment call audio recording | `backend/app/services/audio_store.py` |

## Persistence

PostgreSQL stores sessions and session groups, call segments (with paths to
recorded audio), speakers, transcript entries, insights (the `questions`
table holds every item type), directives, documents, agent configurations
and per-session overrides, offerings and knowledge sources, and encrypted
provider credentials. Recorded audio and downloaded model weights live on
disk under `DATA_DIR` (a Docker volume in Compose).
