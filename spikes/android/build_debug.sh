#!/usr/bin/env bash
# Shared by the disposable emulator and Kotlin analysis jobs on hosted Linux.
set -euo pipefail
test -s "$ANDROID_HOME/licenses/android-sdk-license"
python prepare.py
curl --fail --location --retry 3 -o "$RUNNER_TEMP/gradle.zip" https://services.gradle.org/distributions/gradle-8.13-bin.zip
echo "20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78  $RUNNER_TEMP/gradle.zip" | sha256sum -c -
unzip -q "$RUNNER_TEMP/gradle.zip" -d "$RUNNER_TEMP"
build_apks() {
    "$RUNNER_TEMP/gradle-8.13/bin/gradle" --no-daemon --no-build-cache --max-workers=2 \
        -Pkotlin.compiler.execution.strategy=in-process assembleDebug
}
# Hosted runners sometimes share a throttled Maven Central address. Retry
# resolution once, only on a 429, keeping the same repositories and versions.
if ! build_apks 2>&1 | tee "$RUNNER_TEMP/android-build.log"; then
    grep -Fq 'Received status code 429' "$RUNNER_TEMP/android-build.log" || exit 1
    sleep 60
    build_apks
fi
check_apk() {
    local apk="$1" variable="$2"
    test -s "$apk"
    "$ANDROID_HOME/build-tools/36.0.0/aapt" dump permissions "$apk" > "$RUNNER_TEMP/permissions"
    if grep -Fq 'android.permission.INTERNET' "$RUNNER_TEMP/permissions"; then exit 1; fi
    if [[ "$variable" == PLAYER_APK ]] && grep -q '^uses-permission' "$RUNNER_TEMP/permissions"; then exit 1; fi
    echo "$variable=$apk" >> "$GITHUB_ENV"
}
check_apk build/outputs/apk/debug/BackchannelSpike-debug.apk PROBE_APK
check_apk player/build/outputs/apk/debug/player-debug.apk PLAYER_APK
