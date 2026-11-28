#!/bin/zsh
# Watch what Relay is doing on this Mac, read-only: python3 -m Host watch. Double-click to open it in Terminal.
# ↑↓ choose a chat or a folder, Enter watches it live (q or Esc comes back to the list), q quits.

printf '\e[8;54;204t'  # make the Terminal window big enough to show a 200 x 50 window whole
cd "${0:A:h:h}" && exec /usr/bin/python3 -m Host watch
