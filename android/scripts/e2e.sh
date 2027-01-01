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
# A second "computer": the same quark web reached at 127.0.0.1 through adb reverse.
adb reverse tcp:8765 tcp:8765
link2=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | head -1)
link2="http://127.0.0.1:8765/?${link2#*\?}"
# A third way in: through the relay (quark relay serve on the computer, see android.yml), which
# the emulator reaches at 127.0.0.1:8790 through adb reverse too. Its link is the second line.
adb reverse tcp:8790 tcp:8790
relay=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | sed -n 2p)
# The conversation test pairs on its own (a pairing code works once).
link3=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | head -1)
# The paste test at 127.0.0.1 (through adb reverse): a secure origin, as https is on a real phone,
# so the page's own Copy can use the clipboard.
link4=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | head -1)
link4="http://127.0.0.1:8765/?${link4#*\?}"
# The download test at 127.0.0.1 too (a pairing code works once; used only if the paste test left no computer paired).
link5=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | head -1)
link5="http://127.0.0.1:8765/?${link5#*\?}"
# The scroll test at 10.0.2.2 as the others (a pairing code works once).
link6=$(HOME="$QUARK_HOME_DIR" python -m quark web --pair --port 8765 | head -1)
echo "Pairing links: ${link%%=*}=… ${link2%%=*}=… ${relay%%\?*}?…"
adb logcat -c
adb shell am instrument -w -e pairLink "$link" -e pairLink2 "$link2" -e relayLink "'$relay'" -e pairLink3 "$link3" -e pairLink4 "$link4" -e pairLink5 "$link5" -e pairLink6 "$link6" \
    -e class "${E2E_CLASSES:-io.github.rmoya81.quark.EndToEndTest,io.github.rmoya81.quark.RelayEndToEndTest,io.github.rmoya81.quark.UpdateBlockedTest,io.github.rmoya81.quark.MicTest,io.github.rmoya81.quark.ReopenConversationTest,io.github.rmoya81.quark.PasteTest,io.github.rmoya81.quark.DownloadTest,io.github.rmoya81.quark.ScrollFollowTest}" \
    io.github.rmoya81.quark.debug.test/androidx.test.runner.AndroidJUnitRunner | tee "$out/instrument.txt"
adb pull /sdcard/Android/data/io.github.rmoya81.quark.debug/files/e2e "$out/" || true
adb logcat -d > "$out/logcat.txt" || true
grep -q "^OK (" "$out/instrument.txt"
