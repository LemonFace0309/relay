# Settings says who can reach a host

Charles, 2026-12-01, about the Other Macs section on the mini's page: "I kind of don't understand". He chose plain words in the section (B) over an info icon (A).

## Why

The section is about access to the host: which Macs can run it. But:
- its title says "Other Macs", yet it lists the Mac you're on as "This Mac";
- "Pair a Mac…" explains itself only in a hover tooltip;
- the sidebar's "Add a Mac…" works the other way round, connecting this Mac to another host, which adds to the muddle.

## Approaches

- **A. An info icon** after the section title, opening a short note. Not chosen:
  - the confusing labels stay;
  - the explanation stays a click away;
  - Settings has no info icons anywhere, because each row explains itself in a grey line.
- **B. Say it in the section (chosen).** Retitle the section, and give pairing a row of its own whose grey line says what it does.

## Design

The host's page in Settings (`reach(_:)` in Sources/RelayForMac/SettingsWindow.swift):

```
Access to Studio Mac mini        ← "Access to this Mac" on the host itself
  Remote access                                          On
  On your tailnet at studio-mac-mini.tail1234.ts.net

  Give another Mac access                       [Make Link…]
  A one-time link to paste into Relay on that Mac

  macbook
  This Mac
```

- **Section title:** "Access to \(place)". `place` is "this Mac" or the host's name, as in "Chats on \(place)".
- **Remote access row:** unchanged, and first.
- **Pairing row:** a `SettingRow` titled "Give another Mac access", with the detail "A one-time link to paste into Relay on that Mac". Its control is a "Make Link…" button, in the style the other rows' buttons use.
  - It shows only while remote access is on, as the button does today.
  - It keeps the tour target "settings.pair".
- **Paired Macs' rows:** unchanged.
- **The pairing sheet's title:** "Give another Mac access to \(hostName)".
- **Every other mention of "Pair a Mac" or "Other Macs" follows:**
  - the subtitle on the Mac being added (Setup/SetupWindow.swift);
  - the setup tour's captions (Setup/SetupTour.swift);
  - PairingLink.swift's comment;
  - README.md.

## Non-goals

- No change to how pairing works.
- No change to the API.
- No change to the sidebar's Add a Mac….
- No change to when the section shows.

## Left to the builder

- The setup subtitle's exact words. It must name Make Link…. It mustn't say the link comes only from the host itself, because any Mac already using the host can make one.
