#!/bin/zsh
# Deploy Relay Host to the Mac mini and check it.
#
#   scripts/deploy-host.sh [ssh-host]      (default: $RELAY_DEPLOY_HOST, or mac-mini)
#
# Needs: the official Tailscale app signed in on this Mac and on the mini, and SSH to the mini
# (Remote Login, or Tailscale SSH). Copies this repository to ~/Developer/relay on the mini,
# installs the LaunchAgent, publishes the API to the tailnet over HTTPS, and runs the doctor.
# It never copies sign-ins: each plan signs in on the mini, from Add account… in Relay for Mac.
set -euo pipefail

MINI="${1:-${RELAY_DEPLOY_HOST:-mac-mini}}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
REMOTE_DIR='~/Developer/relay'
TAILSCALE_CLI='/Applications/Tailscale.app/Contents/MacOS/Tailscale'

say() { print -r -- "→ $*"; }
fail() { print -r -- "✗ $*" >&2; exit 1; }

say "Checking SSH to $MINI"
ssh -o BatchMode=yes -o ConnectTimeout=8 "$MINI" true 2>/dev/null \
  || fail "Can't reach $MINI over SSH. Sign in to Tailscale on both Macs, turn on Remote Login on the mini (System Settings › General › Sharing), then try again."

say "Checking the mini's tools"
missing=$(ssh "$MINI" zsh -l <<'CHECK'
m=""
[ -x /usr/bin/python3 ] || m="$m python3 (xcode-select --install)"
command -v tmux >/dev/null || m="$m tmux (brew install tmux)"
command -v claude >/dev/null || m="$m claude (curl -fsSL https://claude.ai/install.sh | bash)"
[ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ] || m="$m Tailscale.app (tailscale.com/download)"
print -r -- "$m"
CHECK
)
[ -z "${missing// /}" ] || fail "Install on the mini first:$missing"

say "Copying the repository to $MINI:$REMOTE_DIR"
ssh "$MINI" "mkdir -p $REMOTE_DIR"
rsync -az --delete \
  --exclude '.build/' --exclude '__pycache__/' --exclude '.superpowers/' --exclude '.DS_Store' \
  "$REPO/" "$MINI:Developer/relay/"

say "Installing the Relay Host LaunchAgent"
ssh "$MINI" "cd $REMOTE_DIR && /usr/bin/python3 -B -m Host install"

say "Publishing the API to the tailnet (HTTPS, tailnet only)"
ssh "$MINI" "'$TAILSCALE_CLI' serve --bg --https=443 http://127.0.0.1:7788"
url=$(ssh "$MINI" "'$TAILSCALE_CLI' status --json" | /usr/bin/python3 -c 'import json,sys; d=json.load(sys.stdin); print("https://" + d["Self"]["DNSName"].rstrip("."))')

say "Running the doctor"
ssh "$MINI" "cd $REMOTE_DIR && /usr/bin/python3 -B -m Host doctor" || true

print -r -- ""
print -r -- "Relay Host is at $url"
print -r -- "Pair this Mac:   ssh $MINI 'cd $REMOTE_DIR && /usr/bin/python3 -B -m Host pair macbook'"
print -r -- "Then open Relay for Mac, enter $url and the token, and add your plans."
