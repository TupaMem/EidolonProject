#!/usr/bin/env bash
# eidolon-input.apk: packages/eidolon-android/input, the keyboard of the small Android, which takes
# what is typed on the Arch side (docs/ANDROID_APPS.md). Part of the android-tools release.
#   ANDROID_JAR=.../android-36/android.jar BUILD_TOOLS=.../build-tools/VERSION KEYS=DIR \
#       bash ci/android/build_input.sh OUT.apk
# KEYS: AOSP's testkey.pk8 and testkey.x509.pem. Android takes no app without a signature; this one
# is part of the image and its signature grants it nothing, so the key that everybody has will do.
set -Eeuo pipefail
out="${1:?usage: $0 OUT.apk}"
src="$(cd "$(dirname "$0")/../.." && pwd)/packages/eidolon-android/input"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/classes" "$tmp/dex"
javac -Xlint:-options --release 17 -cp "${ANDROID_JAR:?}" -d "$tmp/classes" "$src"/src/InputService.java "$src"/src/Link.java
mapfile -t classes < <(find "$tmp/classes" -name '*.class' | LC_ALL=C sort)
java -cp "${BUILD_TOOLS:?}/lib/d8.jar" com.android.tools.r8.D8 --release --min-api 34 --lib "$ANDROID_JAR" --output "$tmp/dex" "${classes[@]}"
"$BUILD_TOOLS/aapt2" compile --dir "$src/res" -o "$tmp/res.zip"
"$BUILD_TOOLS/aapt2" link -I "$ANDROID_JAR" --manifest "$src/AndroidManifest.xml" -o "$tmp/app.apk" "$tmp/res.zip"
touch -d '1980-01-01 00:00:00' "$tmp/dex/classes.dex"
(cd "$tmp/dex" && zip -q -X "$tmp/app.apk" classes.dex)
"$BUILD_TOOLS/zipalign" -f 4 "$tmp/app.apk" "$tmp/aligned.apk"
"$BUILD_TOOLS/apksigner" sign --key "${KEYS:?}/testkey.pk8" --cert "$KEYS/testkey.x509.pem" --min-sdk-version 34 \
    --v1-signing-enabled false --v2-signing-enabled true --v3-signing-enabled false --v4-signing-enabled false \
    --out "$tmp/signed.apk" "$tmp/aligned.apk"
"$BUILD_TOOLS/apksigner" verify --min-sdk-version 34 "$tmp/signed.apk"
"$BUILD_TOOLS/aapt2" dump badging "$tmp/signed.apk" | tee "$tmp/badging"   # Android has to see a keyboard in it
grep -q "^package: name='org.eidolon.input'" "$tmp/badging"
grep -q "provides-component:'ime'" "$tmp/badging"
cp "$tmp/signed.apk" "$out"
