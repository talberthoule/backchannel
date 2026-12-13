# Android feasibility results, December 13, 2026

**Hold the native build.** These are emulator results for ALP-390.
It clears the mechanics of playback capture. Neither the far-end conference
audio requirement nor the Nano capacity requirement has been demonstrated.

## Reproduction

[GitHub Actions run 49129036382](https://github.com/talberthoule/backchannel/actions/runs/49129036382)
ran on commit `7b32e7bcfcc1a3662e467b7daafda7c3d9ce5103`.
The hosted SDK built the [diagnostic APK](../../../spikes/android/README.md)
version 0.1, with no INTERNET permission in its merged manifest.
The driver was [Google Artemis](https://github.com/google/artemis/tree/351ca8422f7b5b54e80a9c1ce03a222e02415b6b)
on a disposable Pixel 6 hardware profile with the Android SDK x86_64 AOSP
image, Android 13 / API 33. The test used a generated tone, an empty emulator
and no accounts. No meeting, transcript, recording or third-party model key
was used. The probe erased its local data at the end of the run.

The repeat on Windows 11 (build 26200) used Android Emulator 37.3.10,
the same AOSP image family and hardware profile, a separate ADB server,
JDK 17 and Gradle 8.13. The locally built APK also passed the merged
permission check. An unresponsive AOSP launcher covered the screen on
the first boot. After dismissing the launcher error, Artemis completed
both controls. The probe's private files directory was empty after erasure.
A second unattended Windows run built offline, cold-booted the read-only
AVD, repeated both sample counts and peaks exactly, then shut down the
emulator and its dedicated ADB server.

## Playback result

The driver launched the app, selected each control and interacted with the
system projection prompt. Each capture was restricted to the test UID and
saved to private storage as 48 kHz mono PCM16. An independent WAV reader
checked the header, duration and peak amplitude.

| Host | Playback | Frames | Duration | Peak absolute PCM16 |
| --- | --- | ---: | ---: | ---: |
| GitHub Actions, Linux | Eligible 440 Hz tone | 382,976 | 7.979 s | 5,000 |
| GitHub Actions, Linux | Capture disabled by player | 384,000 | 8.000 s | 0 |
| Local Windows | Eligible 440 Hz tone | 384,000 | 8.000 s | 5,000 |
| Local Windows | Capture disabled by player | 384,000 | 8.000 s | 0 |

[Android's playback capture rules](https://developer.android.com/media/platform/av-capture)
limit eligible usages to media, game and unknown. Conferencing apps can
also choose capture policies. A silent control is useful evidence that
recording samples alone cannot establish a working far-end channel.
The OS consent prompt and foreground notification belong in the test plan.

| Client | Installed version | Far-end speech | Notification acceptable |
| --- | --- | --- | --- |
| Teams | Absent | Unmeasured | Unmeasured |
| Google Meet | Absent | Unmeasured | Unmeasured |
| Zoom | Absent | Unmeasured | Unmeasured |

No permission to record participants can be inferred from automation of
the synthetic fixture. For an authorized field test, use a separate remote
speaker reading a known phrase while the local participant stays silent.
Record client version, device and OS. Verify the words in the WAV before
deciding whether the phone can replace desktop capture. If Teams is silent,
reconsider the product before starting an implementation.

## Cross-app playback isolation

[Run 49135772549](https://github.com/talberthoule/backchannel/actions/runs/49135772549)
used [the two-APK probe](https://github.com/talberthoule/backchannel/commit/fc8ce1d2d467258509552ab87aa4c7df851bc1f2)
on the same Android 13 profile. A permission-free player (version 0.1)
generated a 660 Hz media tone in a separate app. Artemis verified distinct
Android user IDs and checked that the player's playback counter advanced
by at least four seconds during every test. The probe (version 0.1) used
the same package selection path as the conference buttons.

| Selected audio | Linux frames | Windows frames | Peak on both hosts |
| --- | ---: | ---: | ---: |
| Independent player, capture allowed | 382,976 | 382,976 | 4,000 |
| Probe's 440 Hz tone, other player still active | 384,000 | 384,000 | 5,000 |
| Probe opted out, other player still allowed | 382,976 | 384,000 | 0 |
| Independent player opted out | 384,000 | 382,976 | 0 |

On both hosts the middle second had an amplitude of 3,999.4 at 660 Hz
in the first recording and 4,999.4 at 440 Hz in the second. The other
frequency measured 0.0 to one decimal place in each sample. The blocked
recordings were silent across the entire file. After erasure the app's
files directory was empty. The driver uninstalled both APKs.

This demonstrates isolation and capture policy enforcement for generated
media. Meeting clients can use different audio routes and policies. The
per-client results above remain open.

## Gemini Nano result

ML Kit GenAI Prompt 1.0.0 returned UNAVAILABLE on both emulators via the
[feature status check](https://developers.google.com/ml-kit/genai/prompt/android/get-started).
Zero inference calls ran. Context limit, latency, JSON validity, semantic
quality and real transcript results are unknown. No other ML Kit feature
can be inferred from Prompt availability. A supported physical device is
needed to evaluate the proposed Nano path on the target phone.

### Checking a Google Play image

The [Android Gemini Nano overview](https://developer.android.com/ai/gemini-nano)
identifies Android AICore as the service running the model. I repeated the
test locally with the [Nano-only driver](../../../spikes/android/README.md#nano-only-test)
on a Pixel 10 Pro AVD with 8 GiB configured RAM. The x86_64 Google Play
image ran Android 17, API 37, build CE2A.260420.051.A2. The OS reported
`sdk_gphone64_x86_64` as the device model.

Google Play Store and Google Play services were installed. Android's
package inventory, including uninstalled system packages, contained no
`com.google.android.aicore`. ML Kit GenAI Prompt 1.0.0 reported
`UNAVAILABLE` twice, including after a 45-second wait and app relaunch.
No audio permissions were granted. No model download or inference ran.
Artemis verified erasure and the runner uninstalled the app.

[Google's setup guide](https://developers.google.com/ml-kit/genai/prompt/android/get-started)
warns that a fresh device may be waiting for configuration. A short retry
alone cannot rule out that delay. The package check is independent evidence
of the missing service in this image. Choosing a Pixel profile does not
provision the services or accelerator of that phone.

A second cold boot of the same local image also checked two other ML Kit
libraries, both at 1.0.0-beta1. No recognition or summary was requested.

| Feature | Options | Local Android 17 result |
| --- | --- | --- |
| [Speech recognition](https://developers.google.com/ml-kit/genai/speech-recognition/android#supported_devices) | Basic, en-US | Unavailable |
| Speech recognition | Advanced, en-US | Unavailable |
| [Summarization](https://developers.google.com/ml-kit/genai/summarization/android) | English conversation, one bullet | Unavailable |

Basic recognition uses a different model from Advanced. Its reported
status on this clean image cannot predict availability on another device.
The test did not query translation, speech synthesis or unrelated vision
features.

The [supported device list](https://developers.google.com/ml-kit/genai#device_support)
and [AICore Developer Preview](https://developers.google.com/ml-kit/genai/aicore-dev-preview)
both point to supported hardware for direct access. Check availability
there first. For any supported run, record the model name, input tokens,
latency, JSON format, detection and speaker attribution separately.
Never move the private meeting to a hosted test device.

| Path | Decision |
| --- | --- |
| On the tested images | No agent qualifies for Nano. Show unavailable and skip analysis. |
| First on-device candidate | Test the objection handler with the production template, increasing recent windows and three consented inputs. Check response usefulness and attribution in addition to JSON format. |
| Longer-context analysis and briefing | Keep unassigned until measurements exist. Never silently switch to cloud inference. |
| Neither engine available | Preserve local capture and transcript work where supported. Make unavailable analysis explicit. |

Private transcripts are outside the automated test. Do not package them,
commit them, record them in logs or send them to a provider. This result
does not justify a v1 implementation issue.
