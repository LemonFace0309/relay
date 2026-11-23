#!/bin/zsh
set -euo pipefail
relay_source_dir="${0:A:h:h}"
relay_workspace_dir="${relay_source_dir:h:h}"
relay_build_dir="${RELAY_BUILD_DIR:-$relay_workspace_dir/work/swift-native}"
relay_archive_path="${RELAY_ARCHIVE_PATH:-$relay_source_dir:h/Claude Relay.zip}"
# File Provider can reattach FinderInfo to .app directories during signing.
# Sign an extensionless bundle first, then copy and archive the sealed result.
relay_app_dir="$relay_build_dir/signing/RelayBundle"
cd "$relay_source_dir"
swift build --build-system native -c release --scratch-path "$relay_build_dir"
relay_binary_dir="$(swift build --build-system native -c release --scratch-path "$relay_build_dir" --show-bin-path)"
# Start the engine folder empty so modules deleted from the source stop shipping.
rm -rf "$relay_app_dir/Contents/Resources/Engine"
mkdir -p "$relay_app_dir/Contents/MacOS" "$relay_app_dir/Contents/Resources/Engine"
cp "$relay_binary_dir/Relay" "$relay_app_dir/Contents/MacOS/Relay"
cp "$relay_source_dir"/Engine/*.py "$relay_app_dir/Contents/Resources/Engine/"
mkdir -p "$relay_build_dir/Relay.iconset"
swift "$relay_source_dir/scripts/make-icon.swift" "$relay_build_dir/relay-icon.png"
for relay_size in 16 32 128 256 512; do
    sips -z "$relay_size" "$relay_size" "$relay_build_dir/relay-icon.png" --out "$relay_build_dir/Relay.iconset/icon_${relay_size}x${relay_size}.png" >/dev/null
    relay_double_size=$((relay_size * 2))
    sips -z "$relay_double_size" "$relay_double_size" "$relay_build_dir/relay-icon.png" --out "$relay_build_dir/Relay.iconset/icon_${relay_size}x${relay_size}@2x.png" >/dev/null
done
iconutil -c icns "$relay_build_dir/Relay.iconset" -o "$relay_app_dir/Contents/Resources/Relay.icns"
/usr/bin/python3 - "$relay_app_dir" <<'PY'
import plistlib,sys
from pathlib import Path
app=Path(sys.argv[1])
info={
 'CFBundleName':'Claude Relay','CFBundleDisplayName':'Relay','CFBundleIdentifier':'com.charles.clauderelay',
 'CFBundleExecutable':'Relay','CFBundlePackageType':'APPL','CFBundleShortVersionString':'0.3.5',
 'CFBundleVersion':'29','LSMinimumSystemVersion':'14.0','LSUIElement':True,
 'CFBundleURLTypes':[{'CFBundleURLName':'Relay workspace','CFBundleURLSchemes':['claude-relay'],'CFBundleTypeRole':'Viewer'}],
 'CFBundleIconFile':'Relay.icns',
 'NSHighResolutionCapable':True,'NSPrincipalClass':'NSApplication',
 'NSAppleEventsUsageDescription':'Relay opens your saved Claude Code conversation in the correct signed-in Claude app instance.',
}
with (app/'Contents/Info.plist').open('wb') as f: plistlib.dump(info,f)
PY
xattr -cr "$relay_app_dir"
relay_signing_identity="${RELAY_SIGNING_IDENTITY:-$(security find-identity -v -p codesigning | awk '/Apple Development:/ {print $2; exit}')}"
codesign --force --timestamp=none --sign "${relay_signing_identity:--}" "$relay_app_dir"
codesign --verify --deep --strict "$relay_app_dir"
relay_workspace_app_dir="$relay_build_dir/signing/WorkspaceLauncher"
mkdir -p "$relay_workspace_app_dir/Contents/MacOS" "$relay_workspace_app_dir/Contents/Resources"
cp "$relay_app_dir/Contents/MacOS/Relay" "$relay_workspace_app_dir/Contents/MacOS/Relay"
cp "$relay_app_dir/Contents/Resources/Relay.icns" "$relay_workspace_app_dir/Contents/Resources/Relay.icns"
/usr/bin/python3 - "$relay_workspace_app_dir" <<'PY'
from pathlib import Path
import plistlib,sys
info={'CFBundleName':'Claude Workspace','CFBundleDisplayName':'Claude Workspace',
 'CFBundleIdentifier':'com.charles.clauderelay.launcher','CFBundleExecutable':'Relay',
 'CFBundlePackageType':'APPL','CFBundleShortVersionString':'0.3.5','CFBundleVersion':'29',
 'LSMinimumSystemVersion':'14.0','LSUIElement':True,'CFBundleIconFile':'Relay.icns',
 'NSPrincipalClass':'NSApplication','NSHighResolutionCapable':True}
with (Path(sys.argv[1])/'Contents/Info.plist').open('wb') as f:plistlib.dump(info,f)
PY
xattr -cr "$relay_workspace_app_dir"
codesign --force --timestamp=none --sign "${relay_signing_identity:--}" "$relay_workspace_app_dir"
codesign --verify --deep --strict "$relay_workspace_app_dir"
/usr/bin/python3 - "$relay_app_dir" "$relay_archive_path" "$relay_workspace_app_dir" <<'PY'
from pathlib import Path
import sys,zipfile
source=Path(sys.argv[1]);archive=Path(sys.argv[2])
with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as output:
 for path in source.rglob('*'):
  if path.is_file(): output.write(path,'Claude Relay.app/'+str(path.relative_to(source)))
 launcher=Path(sys.argv[3])
 for path in launcher.rglob('*'):
  if path.is_file():output.write(path,'Claude Workspace.app/'+str(path.relative_to(launcher)))
PY
print "Signed bundle: $relay_app_dir"
print "Archive: $relay_archive_path"
