#!/usr/bin/env bash
# eidolon-apps.jar: packages/eidolon-android/apps/Apps.java for the small
# Android (app icons for the menu). Not yet part of the android-tools release.
#   ANDROID_JAR=.../android-36/android.jar D8_JAR=.../lib/d8.jar bash ci/android/build_apps.sh OUT.jar
set -Eeuo pipefail
out="${1:?usage: $0 OUT.jar}"
src="$(cd "$(dirname "$0")/../.." && pwd)/packages/eidolon-android/apps/Apps.java"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
javac -Xlint:-options --release 17 -cp "${ANDROID_JAR:?}" -d "$tmp" "$src"
java -cp "${D8_JAR:?}" com.android.tools.r8.D8 --min-api 34 --lib "$ANDROID_JAR" --output "$out" "$tmp"/*.class
