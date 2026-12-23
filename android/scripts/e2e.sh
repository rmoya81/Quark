#!/usr/bin/env bash
# The device test (app/src/androidTest/.../EndToEndTest.kt) on a running emulator, against a
# `quark web` started with QUARK_HOME_DIR as its HOME (see .github/workflows/android.yml).
set -uo pipefail
cd "$(dirname "$0")/.."
out="${E2E_OUT:-build/e2e}"
mkdir -p "$out"
# A fresh emulator's Google Play services restart and update themselves in the first minutes
# (taking apps that use them down) and refuse push registrations until the device checked in.
echo "Waiting for Google Play services to settle…"
sleep 120
adb install -r -g app/build/outputs/apk/github/debug/app-github-debug.apk
adb install -r app/build/outputs/apk/androidTest/github/debug/app-github-debug-androidTest.apk
link=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | head -1)
echo "Pairing link: ${link%%=*}=…"
adb logcat -c
adb shell am instrument -w -e pairLink "$link" -e class io.github.rmoya81.quark.EndToEndTest \
    io.github.rmoya81.quark.debug.test/androidx.test.runner.AndroidJUnitRunner | tee "$out/instrument.txt"
adb pull /sdcard/Android/data/io.github.rmoya81.quark.debug/files/e2e "$out/" || true
adb logcat -d > "$out/logcat.txt" || true
grep -q "^OK (" "$out/instrument.txt"
