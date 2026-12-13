#!/usr/bin/env bash
# Shared by the disposable emulator and Kotlin analysis jobs on hosted Linux.
set -euo pipefail
test -s "$ANDROID_HOME/licenses/android-sdk-license"
python prepare.py
curl --fail --location --retry 3 -o "$RUNNER_TEMP/gradle.zip" https://services.gradle.org/distributions/gradle-8.13-bin.zip
echo "20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78  $RUNNER_TEMP/gradle.zip" | sha256sum -c -
unzip -q "$RUNNER_TEMP/gradle.zip" -d "$RUNNER_TEMP"
"$RUNNER_TEMP/gradle-8.13/bin/gradle" --no-daemon --no-build-cache -Pkotlin.compiler.execution.strategy=in-process assembleDebug
apk="$(find build/outputs/apk/debug -name '*.apk' -print -quit)"
test -s "$apk"
"$ANDROID_HOME/build-tools/36.0.0/aapt" dump permissions "$apk" > "$RUNNER_TEMP/permissions"
if grep -Fq 'android.permission.INTERNET' "$RUNNER_TEMP/permissions"; then exit 1; fi
echo "PROBE_APK=$apk" >> "$GITHUB_ENV"
