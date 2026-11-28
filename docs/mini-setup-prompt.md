You're on charless-mac-mini-m6, my Mac mini. Help me set it up as the home for Relay Host, using computer use wherever a step needs the GUI. Work through the steps in order, check each one with the command given, and stop to ask me when a step needs a decision I haven't made here.

## Context

Relay Host will run my Claude Code sessions on this mini around the clock, under several Claude subscriptions ("plans"). It keeps each session in tmux, and I'll drive them from my MacBook Pro with an app called Relay for Mac, over Tailscale. The code is in my private repo github.com/LemonFace0309/relay. Claude on my MacBook is building the host on the `relay-host-core` branch and will deploy it to this mini over SSH. Your job is only the groundwork below.

## Ground rules

- I type every password, sign-in and verification code myself. When a step reaches one, stop and tell me what to type and where. Never type them for me.
- I've already decided the changes listed below, so make them. Ask before changing anything else.
- Don't sign any Claude plan in (`claude auth login`), don't install a Relay LaunchAgent, and don't run `tailscale serve`. Those happen later, from the MacBook.

## Steps

1. **Identify the machine.** Run:
   `scutil --get ComputerName; sw_vers -productVersion; whoami; sysctl -n hw.memsize | awk '{print $1/1073741824 " GB"}'; df -h / | tail -1`
2. **Command Line Tools.**
   - If `xcode-select -p` fails, run `xcode-select --install` and click Install in the dialog.
   - Check: `/usr/bin/python3 --version && git --version`
3. **Homebrew, tmux, mosh and the GitHub CLI.**
   - If `command -v brew` finds nothing, install Homebrew from https://brew.sh. I'll type my password at its prompt. Then follow its instructions to add it to my PATH.
   - Then run `brew install tmux mosh gh`.
   - Check: `tmux -V; mosh --version | head -1; gh --version | head -1`
4. **Claude Code.**
   - If `command -v claude` finds nothing, run `curl -fsSL https://claude.ai/install.sh | bash`.
   - Check: `claude --version`
5. **Tailscale.**
   - Install the official Tailscale app from https://tailscale.com/download/mac if it isn't in /Applications.
   - Open it and click Log in. I'll sign in with the same account as my MacBook.
   - Check: `/Applications/Tailscale.app/Contents/MacOS/Tailscale status` lists this mini as online.
   - Note the mini's name and address with these commands:
     `/Applications/Tailscale.app/Contents/MacOS/Tailscale status --json | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"])'`
     `/Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4`
6. **Remote Login.**
   - Turn on System Settings › General › Sharing › Remote Login, for my user.
   - Then let my MacBook in with its key. Create `~/.ssh` (mode 700) if needed, and append this line to `~/.ssh/authorized_keys` (mode 600), unless it's already there:
     ```
     ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKUBlthQCoZ/gsvUal2vLO5I7PWe2/pcjnpPzDsBD/iu macbook-relay-deploy
     ```
   - Check: `nc -z localhost 22 && echo ssh-ok`
7. **Stay awake and logged in.** I've decided on FileVault off with automatic login, so the mini comes all the way back after a power cut (Relay Host's design, section 4.7).
   - Run `sudo pmset -a sleep 0 disksleep 0 displaysleep 0 womp 1 autorestart 1 powernap 0`. I'll type my password.
   - In System Settings › Lock Screen, set the screen saver and turning the display off to Never, and "Require password after screen saver begins or display is turned off" to Never.
   - In System Settings › Users & Groups, set "Automatically log in as" to my user. If FileVault is on (`fdesetup status`), tell me before turning it off: decryption runs in the background and takes a while.
   - Check: `pmset -g | grep -E ' sleep|disksleep|displaysleep|autorestart|womp|powernap'; fdesetup status`
8. **The repo.**
   - Run `gh auth login --web --git-protocol https`. I'll finish the sign-in in the browser.
   - Then run `gh repo clone LemonFace0309/relay ~/Developer/relay && git -C ~/Developer/relay checkout relay-host-core`.
   - Check: `git -C ~/Developer/relay log --oneline -1`
9. **Report.** Give me one block I can paste back into my MacBook session, with:
   - the computer name, macOS version, user, memory and free disk;
   - the versions of python3, git, tmux, mosh, gh and claude;
   - the Tailscale DNS name and IP, and whether my MacBook shows in `tailscale status`;
   - whether Remote Login is on, and whether the key was added;
   - automatic login, FileVault status and the pmset values;
   - the repo path, branch and last commit;
   - anything you skipped or that failed, with the exact error.
