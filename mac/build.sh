#!/bin/bash
# Builds RevyBirdr Bird Tagger.app — a native Mac wrapper around the local web app.
# Requires macOS 13+, Xcode command-line tools (swiftc, codesign) and Python 3 at runtime.
set -euo pipefail

MAC_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$MAC_DIR/.." && pwd)"
BUILD_DIR="$MAC_DIR/build"
APP="$BUILD_DIR/RevyBirdr Bird Tagger.app"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/tools/bin"

cp "$MAC_DIR/Info.plist" "$APP/Contents/Info.plist"
printf 'APPL????' > "$APP/Contents/PkgInfo"

# Web UI, pipeline tools and a compiled copy of the metadata helper.
cp -R "$ROOT/app" "$APP/Contents/Resources/app"
cp "$ROOT/tools/pipeline.py" "$APP/Contents/Resources/tools/pipeline.py"
cp "$ROOT/tools/serve.py" "$APP/Contents/Resources/tools/serve.py"

cat > "$APP/Contents/Resources/config.json" <<'JSON'
{
  "incomingDir": "~/Pictures",
  "ebirdDir": "~/Downloads",
  "port": 8765,
  "burstGapSeconds": 120,
  "burstLocationJumpMeters": 800,
  "checklistWindowMinutes": 240,
  "gpsRadiusKm": 8,
  "thumbSize": 480,
  "previewSize": 1600
}
JSON

ARCH="$(uname -m)"
SDK="$(xcrun --show-sdk-path)"

echo "Compiling metadata helper…"
swiftc -O -swift-version 5 -target "${ARCH}-apple-macos13.0" -sdk "$SDK" \
  -framework CoreGraphics -framework ImageIO \
  "$ROOT/tools/birdmeta.swift" \
  -o "$APP/Contents/Resources/tools/bin/birdmeta"

echo "Building app icon…"
swiftc -O -swift-version 5 -target "${ARCH}-apple-macos13.0" -sdk "$SDK" \
  -framework AppKit \
  "$MAC_DIR/tools/SvgToPng.swift" \
  -o "$BUILD_DIR/svgtopng"
"$BUILD_DIR/svgtopng" "$MAC_DIR/AppIcon.svg" "$BUILD_DIR/AppIcon-1024.png" 1024
swiftc -O -swift-version 5 -target "${ARCH}-apple-macos13.0" -sdk "$SDK" \
  -framework CoreGraphics -framework ImageIO -framework UniformTypeIdentifiers \
  "$MAC_DIR/tools/MakeIcns.swift" \
  -o "$BUILD_DIR/makeicns"
"$BUILD_DIR/makeicns" "$BUILD_DIR/AppIcon-1024.png" "$APP/Contents/Resources/AppIcon.icns"

echo "Compiling app wrapper…"
swiftc -O -swift-version 5 \
  -target "${ARCH}-apple-macos13.0" \
  -sdk "$SDK" \
  -framework AppKit -framework WebKit \
  "$MAC_DIR"/Sources/*.swift \
  -o "$APP/Contents/MacOS/BirdTagger"

# Ad-hoc signature so the app runs locally without a developer account.
sleep 1
SIGNED=0
for attempt in 1 2 3 4 5; do
  xattr -cr "$APP" 2>/dev/null || true
  if codesign --force --sign - "$APP" 2>/dev/null; then
    SIGNED=1
    break
  fi
  sleep 2
done
if [ "$SIGNED" -ne 1 ]; then
  echo "warning: ad-hoc codesign failed; the app may still open locally" >&2
fi

echo "Built $APP"
