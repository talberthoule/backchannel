# Choosing a local speech model

## Choose a model for this computer

An untested installation starts with Whisper Base to keep the first
download small and support languages beyond Parakeet's coverage. In
**Admin > Transcription & Audio**, set the meeting language and run the
local fit test. A current result that keeps up with live speech can offer
Parakeet v3 or Whisper Turbo in place of Base. Select the suggestion to
apply it. Existing choices stay in place until you change them. Fluid
Speech Pro and Nemotron Unified remain manual choices.

Lightweight live diarization allows at least 950 ms of silence before
closing a local turn. Stop still flushes immediately. Stronger local
models can keep clear, short single-word replies. Whisper Base keeps its
stricter filter. Repeated stage directions and counting runs are filtered.


For a first pass, keep your current transcription model. Try **Fluid Speech Pro**
if distant voices in meeting recordings are hard to follow and you have room for
a larger download. Try **Nemotron Unified ASR** for a smaller download or
German meetings. Keep **Parakeet v3** for fast local transcription and its
separate live captioner. For Japanese, Chinese or Korean, try **Whisper Large
v3 Turbo**.

## Try a model on your machine

1. Open **Admin > Transcription & Audio**. Choose the saved transcript model.
   The two experimental choices detect the language automatically within the
   [supported languages](audio-pipeline.md#batch-transcription). The display
   language and the live caption model are separate settings.
2. Import a short recording you have permission to use. The first run downloads
   about 2.7 GB for Fluid (FP32) or 0.7 GB for Unified (INT8) from Hugging Face.
   Backchannel checks pinned file hashes before loading. Leave space for the
   download and working memory. The fit test skips these choices until cached.
   They can be timed after download, but automatic recommendations exclude them.
3. Run the local fit test and compare the transcript with what you heard.
   Check names, figures and brief replies. To switch back, select your previous
   model. Previously saved transcripts stay as they were.

Local speech recognition needs no provider key. For a fully local meeting,
also choose local interim captions, configure an on-premises analysis endpoint
or disable cloud agents, and turn on [Privacy First](configuration.md#privacy-first-local-only-mode).
Cache the chosen models before disconnecting.

## Optional speaker labels for imported files

Nemotron 3 Diarization identifies speaker turns in **new audio file imports**.
Live calls and re-transcription retain their existing speaker pipeline.
A speaker with less than four seconds of total speech can have text saved
without a participant name. When voices overlap on a mono track, the importer
assigns the shared audio once to avoid repeating text.

1. Install the CPU build of [NVIDIA NeMo-Speech.cpp](https://github.com/NVIDIA/NeMo-Speech.cpp/releases/tag/v0.3.1)
   for your platform from the publisher. Verify its checksum against the release
   and keep the accompanying libraries together. The Windows x64 CPU build of
   v0.3.1 was used for the comparison below. Backchannel does not install a
   native executable for you.
2. Set `NEMOTRON_DIARIZATION_CLI` to the absolute path of the installed
   `nemo-speech` or `nemo-speech.exe` in the backend process environment.
   For example, in PowerShell before launching Backchannel, run
   `$env:NEMOTRON_DIARIZATION_CLI = 'C:\Tools\nemo-speech\bin\nemo-speech.exe'`.
   In a container, mount a compatible Linux build and its libraries read-only
   and set the variable to the path **inside** the backend container.
3. Restart Backchannel and import a test file. The first run downloads about
   107 MB of weights. The helper runs locally in CPU offline mode. A temporary
   WAV and speaker timings are removed after processing. Allow space for
   about 115 MB per hour of uncompressed audio.
4. To revert, clear the variable and restart. An invalid installation fails
   the import so you know which pipeline was used.

## Measured results

These are small unattended Windows CPU comparisons on public audio. They
measure specific models and recordings. They do not predict accuracy for every
accent, device, language or meeting.

Word error rate counts substitutions, insertions and deletions per reference
word. Lower is better. Each recognizer received the same 16 kHz mono clips
with the app's local energy and text filters enabled, cached weights and ONNX
Runtime 1.21.1. The scorer disabled Python socket connections and DNS lookups.

| Saved transcript model | Meeting speech, 54 clips | Short replies, 20 clips | English, 16 clips | German, 16 clips | Meeting processing time per minute of audio |
| --- | ---: | ---: | ---: | ---: | ---: |
| Whisper Base | 51.73% | 107.04% | 13.93% | 20.31% | 39.5 s |
| Parakeet v2 (English only) | 27.84% | 61.97% | 8.08% | - | 9.5 s |
| Parakeet v3 | 34.27% | 60.56% | 8.91% | 7.20% | 4.1 s |
| Fluid Speech Pro | 27.68% | 56.34% | 9.47% | 4.37% | 9.2 s |
| Nemotron Unified ASR | 30.31% | 66.20% | 8.08% | 3.08% | 4.9 s |

Fluid and English-only Parakeet v2 differed by one word error across 607
reference words. That gap is too small to recommend switching from v2 for
English alone. Error rates can exceed 100% when a recognizer adds words.

Timings exclude loading, speaker processing and analysis. Other work on the
machine varied. Short replies remain difficult and individual scores can move
substantially on small samples. Neither new recognizer supplies live captions.

In a separate speaker test, **Nemotron 3 scored 26.6% diarization error**
and **Silero plus WeSpeaker scored 58.9%**. We compared raw speaker turns
before merging overlaps for transcription. The test counted missed, extra and
misassigned speaker time at 10 ms intervals, including overlapping voices, with
no boundary tolerance and the best speaker label assignment per recording.
It used the first four minutes of six four-speaker meetings (EN2002b, TS3003a,
ES2004c, ES2004b, TS3003b and IS1009a). This is a file import result. Live
caption delay and performance under a full dual-track call still need testing.

## Repeat the transcription comparison

Install the backend requirements on Python 3.12. Use an isolated `DATA_DIR`
and cache each model there first. Create a UTF-8 JSON manifest beside your
mono 16 kHz WAV files. For example, a one-recording manifest could contain

```json
[
  {"audio": "sample.wav", "group": "meeting", "reference": "We agreed to ship on Friday"}
]
```

From the repository root, run each model in a separate process.

```powershell
$env:DATA_DIR = 'C:\BackchannelTest'
foreach ($model in 'local-parakeet-tdt-0.6b-v3','local-fluid-speech-pro','local-nemotron-unified-asr') {
  python backend/scripts/compare_local_speech.py ./fixtures/asr.json $model
}
```

The command prints aggregate JSON including error rate, elapsed time divided
by audio duration, CPU time and p95 clip time. Add `--raw` to bypass the
app filters. Use `--groups meeting` to limit a run. Groups beginning with
`ja` or `zh` use character error rate. An empty reference counts unexpected
speech. For a network isolation guarantee, also block outbound traffic at
the OS level.

## Sources and attribution

The meeting samples use the [AMI Meeting Corpus, Edinburgh CSTR](https://huggingface.co/datasets/edinburghcstr/ami)
single distant microphone recordings. We took the first 54 eligible segments
of 2 to 12 seconds and the first 20 of 0.55 to 1.7 seconds in the sampled
shard. Speaker references came from [AMI speaker annotations](https://huggingface.co/datasets/diarizers-community/ami).
Read speech used [Google FLEURS](https://huggingface.co/datasets/google/fleurs)
English US and German test recordings. Clips were converted to PCM16 and
text normalized for scoring. The public audio is not distributed with the app.

[FluidVoice Labs Fluid Speech Pro ONNX](https://huggingface.co/FluidVoice-Labs/fluid-speech-pro-onnx)
is credited under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
For the other weights, see [NVIDIA Nemotron Labs Unified ASR](https://huggingface.co/nvidia/nemotron-labs-unified-asr-0.6b),
[the Pisar ONNX conversion](https://huggingface.co/pisar/nemotron-unified-asr-0.6b-sherpa-onnx)
and [NVIDIA Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization).
Each model retains its own license.
