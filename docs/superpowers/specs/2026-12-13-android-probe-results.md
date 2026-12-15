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

### Token limit and structured output

A further Windows cold boot of the Android 17 image tested
[structured output availability](https://developers.google.com/ml-kit/genai/prompt/android/structured-output)
using ML Kit Prompt 1.0.0. The advertised feature list omitted
`STRUCTURED_OUTPUT`. The Prompt API also returned unavailable. The same
result held after a 45-second wait and relaunch. Artemis verified erasure
and removed the APK. No schema request ran.

The probe now records the [combined input and output limit](https://developers.google.com/android/reference/com/google/mlkit/genai/prompt/GenerativeModel#getTokenLimit())
when available on a working model. No such measurement is available here.

The synthetic sweep skips a request that leaves no room for a reply and
continues testing larger sizes after a malformed response. It reports
the largest input that returned a valid object and the median time for
valid replies separately. Malformed JSON may be a formatting problem at
any input size. A successful parse cannot demonstrate accurate detection.

### Local desktop comparison

The [Chrome Prompt API](https://developer.chrome.com/docs/ai/prompt-api)
provides a separate way to test prompts when the Android model cannot run.
These observations apply only to Windows 11 and Chrome 158.0.8127.108.
After downloading the model, an isolated browser profile ran offline.
Each trial used a fresh session clone. Neither the desktop model version
nor its token budget establishes what a physical phone can do.

The probe's three fictional endings covered price resistance, timing
resistance and a neutral thank-you. Each ending ran at five lengths from
512 to 16,384 characters. The largest measured request used 6,354 of
9,216 reported tokens. The first 32,768-character sample needed 12,012
tokens and was skipped before generation.

| Method | Valid objects | Positive windows detected | Neutral false alerts | Median generation |
| --- | ---: | ---: | ---: | ---: |
| Plain text | 0/15 | Unscored | Unscored | 8,495 ms |
| [Constrained output](https://developer.chrome.com/docs/ai/structured-output-for-prompt-api) | 15/15 | 10/10 | 5/5 | 8,856 ms |

All plain replies included Markdown fences. Only eight of ten positive
constrained replies had exactly one objection assigned to the buyer.
The same three endings were repeated at different lengths. This is a
format and sensitivity check, with very few independent examples.

A separate experiment classified only the last buyer reply. It detected
all eight objections and misclassified three of eight neutral replies.
Median generation was 549 ms. This task omitted response drafting and
most of the context. Compare both tasks on the target phone with new
ordinary questions and resolved objections before choosing a model.

## December 15 cleanup and playback retest

The Windows host rebuilt debug version 0.1 offline and ran the two APKs on a
disposable Android 13 (API 33, x86_64) AOSP emulator. Neither APK requested
internet access. The separate 660 Hz player produced 382,976 frames with
peak 4,000. The 440 Hz probe produced 384,000 with peak 5,000. In the middle
second each recording had zero measured amplitude at the other frequency.
The two opt-out controls produced 384,000 and 382,976 silent frames,
respectively. No calls or private inputs were involved.

Artemis placed a nonempty directory at one synthetic input path and empty
files at the other two. The first erase attempt displayed a warning and
left only the obstructed directory. After removing its child, Artemis
retried, verified the empty files directory and uninstalled both APKs.
This exercises failure and retry on the debug probe. It gives no evidence
about remote speech from a conferencing client.

## Recommendation

| Path | Decision |
| --- | --- |
| On the tested images | No agent qualifies for Nano. Show unavailable and skip analysis. |
| First on-device candidate | Test the objection handler with the production template, increasing recent windows and three consented inputs. Check response usefulness and attribution in addition to JSON format. |
| Longer-context analysis and briefing | Keep unassigned until measurements exist. Never silently switch to cloud inference. |
| Neither engine available | Preserve local capture and transcript work where supported. Make unavailable analysis explicit. |

Private transcripts are outside the automated test. Do not package them,
commit them, record them in logs or send them to a provider. This result
does not justify a v1 implementation issue.
