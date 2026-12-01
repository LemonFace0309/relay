# Working on Relay

Relay is two programs. **Relay Host** (`Host/`, Python 3.9 standard library only) runs on each Mac that does the work: it keeps the accounts, runs a Remote Control server per folder, and serves the API in [docs/superpowers/specs/2026-11-25-relay-host-api.md](docs/superpowers/specs/2026-11-25-relay-host-api.md). **Relay for Mac** (`Sources/RelayForMac`, its model in `Sources/RelayHostKit`) is the menu bar app: setup, the panel and Settings, for any number of Macs that run Relay Host, this one among them.

## The app's parts

- `RelayHostKit/Hosts.swift`: the Macs this Mac knows (`HostList`) and which one the panel follows. Tokens live in a `TokenStore` (the Keychain in the app); this Mac's own Relay Host is reached with the token in its `local-token` file. The one pairing from before the list moves into it on first launch.
- `RelayHostKit/PairingLink.swift`: `relay://pair?host=…&code=…&name=…`, as Relay Host makes it (`Host/pairing.py`), read however it was pasted.
- `RelayForMac/AppModel.swift`: following a Mac, pairing by link or by token, setting Relay Host up here, turning it off.
- `RelayForMac/LocalHost.swift`: what Relay Host needs on this Mac, installing the copy inside the app to `~/Library/Application Support/Claude Relay/runtime`, updating it when the app's copy is newer, and turning it off. A LaunchAgent that runs Relay Host from another folder, as a checkout's does, is left alone.
- `RelayForMac/Setup/`: the setup window. `SetupFlow` is its state, `SetupWindow` its pages, and `Stage` the animation above them; each has a storyboard at its top.
- `RelayForMac/SettingsWindow.swift`: General, and Macs, where each Mac's own settings are.

## Trial runs

A trial run touches nothing of your real setup: its own defaults, tokens in a file instead of the Keychain, no login item, and a Relay Host of its own on port 7790 under the LaunchAgent `dev.relay.host.sandbox`, rooted in the trial's folder.

```sh
scripts/build-mac-client.sh            # RELAY_SIGNING_IDENTITY=- signs it ad hoc
RELAY_FOR_MAC_SANDBOX=/tmp/relay-trial RELAY_FOR_MAC_SANDBOX_RESET=1 \
  ".build/Relay for Mac.app/Contents/MacOS/RelayForMac"
```

| Variable | What it does |
|---|---|
| `RELAY_FOR_MAC_SANDBOX` | a folder: the trial's defaults, tokens and Relay Host live there |
| `RELAY_FOR_MAC_SANDBOX_RESET=1` | starts the trial from nothing |
| `RELAY_FOR_MAC_SANDBOX_PORT` | the trial Relay Host's port, 7790 unless set |
| `RELAY_FOR_MAC_HOST`, `RELAY_FOR_MAC_TOKEN` | follow that host for this run alone, as the mock host |
| `RELAY_FOR_MAC_MODEL` | "MacBook Pro", say: shows the app as on that kind of Mac |
| `RELAY_FOR_MAC_APPEARANCE` | `light` or `dark` |
| `RELAY_HOST_SOURCE` | the Relay Host a bare `swift run` build installs, when it can't find a checkout around itself |
| `RELAY_FOR_MAC_CLAUDE_APPS=1` | turns Settings › Claude › Open Claude when you switch on for the run. A trial keeps its Claude copies in `<folder>/claude-apps` and Claude · Relay in `<folder>/Applications` |
| `RELAY_CLAUDE_APPS` | for Claude · Relay: the copies' folder, a trial's `claude-apps`. Open it as Spotlight would with `open --env RELAY_CLAUDE_APPS=<folder>/claude-apps "<folder>/Applications/Claude · Relay.app"` |

Turn a trial's Relay Host off from its Settings, or with `RELAY_HOST_ROOT=<folder>/host-root RELAY_HOST_PORT=7790 RELAY_HOST_LABEL=dev.relay.host.sandbox /usr/bin/python3 -m Host uninstall` from `<folder>/runtime`, then delete the folder: it holds a copy of Claude Code.

## The mock host

`scripts/mock-host.py` stands in for Relay Host, with every route the app calls. `--fresh` starts it with no accounts and no folders, as a Mac just set up. It takes the pairing code `mock-code`:

```
relay://pair?host=http%3A%2F%2F127.0.0.1%3A7799&code=mock-code&name=Mock%20Mac%20mini
```

## Seeing each screen without clicking

The app captures its own windows, so a shell with no screen recording can check them by eye.

| Variable | What it does |
|---|---|
| `RELAY_FOR_MAC_SNAPSHOTS` | a folder: a PNG of each window, every 1.5 s (`RELAY_FOR_MAC_SNAPSHOT_SECONDS` for another pace) |
| `RELAY_FOR_MAC_SNAPSHOT_FRAMES=1` | numbers every capture, for reading motion frame by frame |
| `RELAY_FOR_MAC_SETUP_TOUR=1` | the setup window walks itself through every page and state, naming each capture; point the app at `mock-host.py --fresh` |
| `RELAY_FOR_MAC_SETUP_TOUR=install` | in a trial, sets Relay Host up for real as This Mac does, holds `RELAY_FOR_MAC_TOUR_HOLD` seconds, then turns it off |
| `RELAY_FOR_MAC_CAPTURE` | `settings` opens Settings (`RELAY_FOR_MAC_SETTINGS_TAB=macs`), `panel` shows the panel in a window of its own; `RELAY_FOR_MAC_TOUR_LINK` pairs with a link first |

A contact sheet reads a motion in one look: `ffmpeg -framerate 1 -i %03d.png -vf "crop=600:300:0:0,tile=6x4" sheet.png` over every second or third frame.

## Tests

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"   # about 15 minutes
swift test
```

Both pass before every commit, and `swift build --build-tests` has no warnings. Relay Host's tests never run the real `claude` (`Tests/host_fakes.py` writes a fake one) and name the tests' Mac "the mini", whatever Mac runs them. Two runs of the Python suite at once, in two checkouts, trip each other up.
