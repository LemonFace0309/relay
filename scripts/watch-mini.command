#!/bin/zsh
# Watch what Relay is doing on this Mac, read-only. Double-click to open it in Terminal.
# It lists Relay's windows: each folder's Remote Control server, each chat Relay brought back or moved
# (a full Claude Code screen), and each account's usage reader. Pick one by number to watch it; Ctrl-b d
# comes back to the list. Nothing you type reaches a chat, and Relay's windows keep their size (200 x 50).
# Chats started from Claude's apps run inside their folder's server, with no screen of their own:
# follow those in Claude's apps.

T=/opt/homebrew/bin/tmux
[[ -x $T ]] || T=tmux
REPO=${0:A:h:h}
LOG="$HOME/Library/Application Support/Claude Relay/host/logs/host.log"

printf '\e[8;54;204t'  # make the Terminal window big enough to show a 200 x 50 window whole

while true; do
  clear
  print "Relay on this Mac, read-only. A window opens full size; Ctrl-b d brings you back here.\n"
  names=(${(f)"$($T -L relay list-windows -t '=relay' -F '#{?pane_dead,,#{window_name}}' 2>/dev/null | grep -v '^$' | grep -vx relay)"})
  if (( ${#names} == 0 )); then
    print "Relay's windows aren't up. Is Relay Host running? (launchctl list | grep dev.relay.host)\n"
  fi
  chats=$(cd "$REPO" && /usr/bin/python3 -m Host ls 2>/dev/null)
  i=0
  for name in $names; do
    i=$((i + 1))
    case $name in
      rc-*)    label="server for ${name#rc-}" ;;
      usage-*) label="usage reader for account ${name#usage-}" ;;
      *)       title=$(print -r -- "$chats" | awk -v id="$name" '$1 == id { folder = $4; $1 = $2 = $3 = $4 = ""; sub(/^ +/, ""); print folder ": " $0 }')
               label="chat in ${title:-$name}" ;;
    esac
    printf '%4d  %s\n' $i "$label"
  done
  print "\n     l  Relay's log, live (Ctrl-c comes back here)\n     q  quit\n"
  read "pick?Watch which? " || exit 0
  case $pick in
    q|Q) exit 0 ;;
    l|L) trap 'true' INT
         tail -n 100 -f "$LOG"
         trap - INT ;;
    <->) (( pick >= 1 && pick <= ${#names} )) || continue
         # A session of its own, grouped with Relay's, so choosing a window here never moves Relay's own.
         $T -L relay kill-session -t '=relay-watch' 2>/dev/null
         $T -L relay new-session -d -s relay-watch -t '=relay'
         $T -L relay select-window -t "=relay-watch:=${names[$pick]}"
         $T -L relay attach-session -f read-only,ignore-size -t '=relay-watch'
         $T -L relay kill-session -t '=relay-watch' 2>/dev/null ;;
  esac
done
