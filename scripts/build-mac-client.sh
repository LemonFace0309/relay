#!/bin/zsh
# Builds Relay for Mac and wraps it in a signed app at .build/Relay for Mac.app. It installs nothing.
set -euo pipefail
source_dir="${0:A:h:h}"
app_dir="$source_dir/.build/Relay for Mac.app"
icon_dir="$source_dir/.build/relay-for-mac-icon"
cd "$source_dir"
swift build -c release --product RelayForMac
swift build -c release --product ClaudeRelay
binary_dir="$(swift build -c release --show-bin-path)"
rm -rf "$app_dir" "$icon_dir"
mkdir -p "$app_dir/Contents/MacOS" "$app_dir/Contents/Resources" "$icon_dir/RelayForMac.iconset"
# swift build writes SDK 14.0 into the binary, and macOS then draws the app in its compatibility look.
# Record the SDK it was really built with, so the app gets the current system design (Liquid Glass on macOS 26).
vtool -set-build-version macos 14.0 "$(xcrun --sdk macosx --show-sdk-version)" -replace \
    -output "$app_dir/Contents/MacOS/RelayForMac" "$binary_dir/RelayForMac"
# Claude · Relay, which Relay for Mac puts in Applications while Open Claude when you switch is on: it opens Claude as
# the account in use (Sources/ClaudeRelay). Its icon is drawn from the Claude app on the Mac it goes to, not here.
launcher_dir="$app_dir/Contents/Helpers/Claude · Relay.app"
mkdir -p "$launcher_dir/Contents/MacOS"
vtool -set-build-version macos 14.0 "$(xcrun --sdk macosx --show-sdk-version)" -replace \
    -output "$launcher_dir/Contents/MacOS/ClaudeRelay" "$binary_dir/ClaudeRelay"
# Relay's mark, drawn by scripts/make-icon.swift with the app's own Sources/RelayForMac/RelayMark.swift.
swiftc -parse-as-library -O -o "$icon_dir/make-icon" \
    "$source_dir/scripts/make-icon.swift" "$source_dir/Sources/RelayForMac/RelayMark.swift"
"$icon_dir/make-icon" "$icon_dir/icon.png"
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$icon_dir/icon.png" --out "$icon_dir/RelayForMac.iconset/icon_${size}x${size}.png" >/dev/null
    double_size=$((size * 2))
    sips -z "$double_size" "$double_size" "$icon_dir/icon.png" --out "$icon_dir/RelayForMac.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$icon_dir/RelayForMac.iconset" -o "$app_dir/Contents/Resources/RelayForMac.icns"
# Relay Host, which the app installs on a Mac it sets up (Sources/RelayForMac/LocalHost.swift): Host/ and the parts
# of Contracts/ it imports, without tests' results or caches, and BUILD, the hash of every file, so the app knows
# when the copy it installed is older than its own.
host_dir="$app_dir/Contents/Resources/RelayHost"
mkdir -p "$host_dir"
rsync -a --exclude '__pycache__/' --exclude '*.pyc' --exclude 'results/' "$source_dir/Host" "$source_dir/Contracts" "$host_dir/"
(cd "$host_dir" && find Host Contracts -type f -name '*.py' | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-16) > "$host_dir/BUILD"
/usr/bin/python3 - "$app_dir" "$(git -C "$source_dir" rev-list --count HEAD 2>/dev/null || print 1)" "$launcher_dir" <<'PY'
import plistlib, sys
from pathlib import Path
info = {
    'CFBundleName': 'Relay for Mac',
    'CFBundleDisplayName': 'Relay for Mac',
    'CFBundleIdentifier': 'com.charles.relayformac',
    'CFBundleExecutable': 'RelayForMac',
    'CFBundlePackageType': 'APPL',
    'CFBundleShortVersionString': '1.0',
    'CFBundleVersion': sys.argv[2],
    'CFBundleIconFile': 'RelayForMac.icns',
    'LSMinimumSystemVersion': '14.0',
    'LSApplicationCategoryType': 'public.app-category.developer-tools',
    'NSHighResolutionCapable': True,
    'NSPrincipalClass': 'NSApplication',
    # A menu bar app: no Dock icon and no menu bar of its own.
    'LSUIElement': True,
    # Plain HTTP only to this Mac and the local network, for a host on http://127.0.0.1 while developing.
    # The mini itself is reached over HTTPS through tailscale serve.
    'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True},
    # relay://pair?… opens setup at pairing, with the link a Mac running Relay made.
    'CFBundleURLTypes': [{'CFBundleURLName': 'Relay pairing link', 'CFBundleURLSchemes': ['relay']}],
}
with (Path(sys.argv[1]) / 'Contents/Info.plist').open('wb') as f:
    plistlib.dump(info, f)
launcher = {
    'CFBundleName': 'Claude · Relay',
    'CFBundleDisplayName': 'Claude · Relay',
    'CFBundleIdentifier': 'com.charles.relayformac.claude',
    'CFBundleExecutable': 'ClaudeRelay',
    'CFBundlePackageType': 'APPL',
    'CFBundleShortVersionString': '1.0',
    # Relay for Mac puts a newer one in Applications in place of the one there.
    'CFBundleVersion': sys.argv[2],
    'LSMinimumSystemVersion': '14.0',
    'NSHighResolutionCapable': True,
    'NSPrincipalClass': 'NSApplication',
    # It opens Claude and quits: no Dock icon and no menu bar of its own.
    'LSUIElement': True,
}
with (Path(sys.argv[3]) / 'Contents/Info.plist').open('wb') as f:
    plistlib.dump(launcher, f)
PY
xattr -cr "$app_dir"
# RELAY_SIGNING_IDENTITY, else the first Apple Development identity, else ad hoc.
signing_identity="${RELAY_SIGNING_IDENTITY:-$(security find-identity -v -p codesigning | awk '/Apple Development:/ {print $2; exit}')}"
codesign --force --timestamp=none --sign "${signing_identity:--}" "$launcher_dir"
codesign --force --timestamp=none --sign "${signing_identity:--}" "$app_dir"
codesign --verify --deep --strict "$app_dir"
print "Signed app: $app_dir"
