# Android diagnostic probes

The debug APK and its test player check Android feasibility in ALP-390. The probe
does not include Backchannel's database, credentials or a production Android
application. Do not distribute either APK. Use a clean emulator for automation.

Run **Android diagnostic probes** manually in GitHub Actions. It builds with
the runner's existing licensed Android SDK, checks that both APKs lack
INTERNET permission and that the player requests no permissions, then boots
an empty Android 13 emulator and uses
[Google Artemis](https://github.com/google/artemis) through its Android ADB
driver. No model key, global IDE setup or cloud agent is needed. The driver
confirms ML Kit Prompt status and distinct app UIDs. It records a separate
660 Hz player, then the probe's 440 Hz tone while that player keeps running.
It checks both frequencies in the middle second and fails if the other tone
exceeds 5 percent of the selected tone. Both apps also opt out of capture
in separate tests. Each blocked recording must stay silent throughout.
The player's playback counter must advance during every recording.
Artemis confirms the projection dialog only for this synthetic test on the
disposable AVD. No WAV or APK is uploaded.

## Local run

Use JDK 17, Python 3.12, Gradle 8.13, Android SDK 36 and a new English API 33
AOSP x86_64 emulator. From this directory run the following.

```sh
python -m unittest test_player_probe
python prepare.py
gradle assembleDebug
```

The preparation script extracts the production objection template, fills in
fictional setup fields and leaves the transcript slot empty. Only the
template belongs in the assets directory. Use the pinned Artemis commit
and frozen dependencies from the workflow, then run this command in that
environment on a fresh AVD.

~~~sh
python emulator_probe.py emulator-5554 \
  build/outputs/apk/debug/BackchannelSpike-debug.apk \
  player/build/outputs/apk/debug/player-debug.apk
~~~

The driver removes both packages at the end. Never use this driver with a
personal device or private data.

## Device check

For a manual test, install the debug APK on a dedicated test phone. Use
a controlled test call with permission from every participant. Use only
fictional test phrases in Teams, Meet or Zoom. The probes show installed
client versions when recognized.
Select that client, accept the recording and Android projection dialogs,
and have only the remote participant speak a known phrase. The foreground
notification includes Stop. Each run captures at most eight seconds from
the selected UID. No microphone fallback, screen frames or audio routing
changes. Review the private files/probe.wav locally before repeating.
A positive amplitude alone does not establish remote speech. Log whether
the phrase is present, notification acceptability, OS and app versions.
Android limits [playback capture](https://developer.android.com/media/platform/av-capture)
to eligible media, game or unknown usages and respects the player's policy.

Use **Test Nano** to query [ML Kit Prompt](https://developers.google.com/ml-kit/genai/prompt/android/get-started)
without triggering a download. If available, it runs three synthetic samples
from short to longer windows. For a separate authorized device study only,
disconnect the phone from all networks before importing inputs. Then place
three approved UTF-8 transcripts in the app's private files directory
as 1.txt through 3.txt. Use S1 and S2 participant labels with the matching
speaker roles. Relaunch and choose **Test three private transcripts**.
Never put private inputs into source, build assets, CI or a shared folder.
The app records only lengths, token counts, timings, schema and detection
checks or error classes in files/nano.jsonl. A syntactically valid response
does not prove useful advice. No cloud fallback is configured.

Use **Erase local probe data**, then uninstall the debug package. A debug
build permits local ADB access. Treat the host and device as trusted.
