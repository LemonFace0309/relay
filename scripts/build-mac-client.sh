#!/bin/zsh
# Builds Relay for Mac and wraps it in a signed app at .build/Relay for Mac.app. It installs nothing.
set -euo pipefail
source_dir="${0:A:h:h}"
app_dir="$source_dir/.build/Relay for Mac.app"
icon_dir="$source_dir/.build/relay-for-mac-icon"
cd "$source_dir"
swift build -c release --product RelayForMac
binary_dir="$(swift build -c release --show-bin-path)"
rm -rf "$app_dir" "$icon_dir"
mkdir -p "$app_dir/Contents/MacOS" "$app_dir/Contents/Resources" "$icon_dir/RelayForMac.iconset"
# swift build writes SDK 14.0 into the binary, and macOS then draws the app in its compatibility look.
# Record the SDK it was really built with, so the app gets the current system design (Liquid Glass on macOS 26).
vtool -set-build-version macos 14.0 "$(xcrun --sdk macosx --show-sdk-version)" -replace \
    -output "$app_dir/Contents/MacOS/RelayForMac" "$binary_dir/RelayForMac"
# Relay's mark, drawn the way scripts/build.sh draws it for Relay.
swift "$source_dir/scripts/make-icon.swift" "$icon_dir/icon.png"
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$icon_dir/icon.png" --out "$icon_dir/RelayForMac.iconset/icon_${size}x${size}.png" >/dev/null
    double_size=$((size * 2))
    sips -z "$double_size" "$double_size" "$icon_dir/icon.png" --out "$icon_dir/RelayForMac.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$icon_dir/RelayForMac.iconset" -o "$app_dir/Contents/Resources/RelayForMac.icns"
/usr/bin/python3 - "$app_dir" <<'PY'
import plistlib, sys
from pathlib import Path
info = {
    'CFBundleName': 'Relay for Mac',
    'CFBundleDisplayName': 'Relay for Mac',
    'CFBundleIdentifier': 'com.charles.relayformac',
    'CFBundleExecutable': 'RelayForMac',
    'CFBundlePackageType': 'APPL',
    'CFBundleShortVersionString': '0.1',
    'CFBundleVersion': '1',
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
}
with (Path(sys.argv[1]) / 'Contents/Info.plist').open('wb') as f:
    plistlib.dump(info, f)
PY
xattr -cr "$app_dir"
# The same identity as scripts/build.sh: RELAY_SIGNING_IDENTITY, else the first Apple Development one, else ad hoc.
signing_identity="${RELAY_SIGNING_IDENTITY:-$(security find-identity -v -p codesigning | awk '/Apple Development:/ {print $2; exit}')}"
codesign --force --timestamp=none --sign "${signing_identity:--}" "$app_dir"
codesign --verify --deep --strict "$app_dir"
print "Signed app: $app_dir"
