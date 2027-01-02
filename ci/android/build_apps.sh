#!/usr/bin/env bash
# eidolon-apps.jar: packages/eidolon-android/apps for the small Android (Apps:
# app icons for the menu; BtBridge: its Bluetooth HAL for Arch; CallAudio: the
# sound of phone calls; Headset: what is in the headset jack; ImeHere: a keyboard for each
# window), part of the android-tools release.
#   ANDROID_JAR=.../android-36/android.jar D8_JAR=.../lib/d8.jar bash ci/android/build_apps.sh OUT.jar
set -Eeuo pipefail
out="${1:?usage: $0 OUT.jar}"
src="$(cd "$(dirname "$0")/../.." && pwd)/packages/eidolon-android/apps"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
javac -Xlint:-options --release 17 -cp "${ANDROID_JAR:?}" -d "$tmp" "$src"/Apps.java "$src"/BtBridge.java "$src"/CallAudio.java "$src"/Headset.java "$src"/ImeHere.java "$src"/Sound.java
# In one order: find lists as the file system does.
mapfile -t classes < <(find "$tmp" -name '*.class' | LC_ALL=C sort)
java -cp "${D8_JAR:?}" com.android.tools.r8.D8 --min-api 34 --lib "$ANDROID_JAR" --output "$out" "${classes[@]}"
