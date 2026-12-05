# Settings Says Who Can Reach a Host: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the host page's Other Macs section say plainly that it controls which Macs can reach the host.

**Architecture:** Only words and one row change in Relay for Mac. The section gets a new title. Pair a Mac… becomes a `SettingRow` with a grey detail line and a Make Link… button. The pairing sheet and every other mention of the old words follow.

**Tech Stack:** Swift 6, SwiftUI, SwiftPM. RelayForMac has no unit-test target, so renders check the views.

**Spec:** docs/superpowers/specs/2026-12-01-settings-access-design.md

## Global Constraints

- Swift and docs only. No change to:
  - how pairing works;
  - the API;
  - the sidebar's Add a Mac…;
  - when the section or the pairing control shows (only while remote access is on).
- Use this copy exactly:
  - section title: `"Access to \(place)"`;
  - row title: `"Give another Mac access"`;
  - row detail: `"A one-time link to paste into Relay on that Mac"`;
  - button: `"Make Link…"`;
  - sheet title: `"Give another Mac access to \(hostName)"`.
- Before the commit:
  - `swift build` with 0 warnings (the existing one in Tests/RelayHostKitTests/LaunchTests.swift:85 isn't yours);
  - `swift test` all passing, with the same count as on main.
- Each commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Don't push, install, deploy, use SSH or LCU, or dispatch subagents.

## Review Focus

1. **Remote access not on** (Turn On showing, or unavailable): there's no pairing row, and the section still reads well.
2. **A long host name** ("Access to Studio Mac mini", or longer): the title wraps or truncates cleanly and never clips.
3. **The host's own screen** (`place` is "this Mac"): the title reads "Access to this Mac", and paired Macs keep their Remove buttons.
4. **Make Link…:** styled like the other rows' buttons, in light and dark.
5. **The setup tour:** it still finds `settings.pair`, and its captions use the new words.

---

### Task 1: Retitle the section, give pairing its own row, and update every mention

**Files:**
- Modify:
  - `Sources/RelayForMac/SettingsWindow.swift` (`reach(_:)` at ~492–528; the pairing sheet's title at ~770);
  - `Sources/RelayForMac/Setup/SetupWindow.swift` (the subtitle at ~666, "Paste the link from Pair a Mac…");
  - `Sources/RelayForMac/Setup/SetupTour.swift` (the captions at ~231 and ~297);
  - `Sources/RelayHostKit/PairingLink.swift` (the doc comment at line 4);
  - `README.md` (line ~34).
- Renders: `/private/tmp/claude-501/-Users-someone-Developer-relay/cf42b645-f39e-4c98-823e-b83cc703fe48/scratchpad/settings-access/`

**Interfaces:**
- Consumes:
  - `SettingsGroup(title:content:)`;
  - `SettingRow(title:detail:warns:control:)`;
  - `RowButtonStyle`;
  - the existing `pairing` state and the `.tourTarget("settings.pair")` modifier.
- Produces: nothing new.

- [ ] **Step 1: Change `reach(_:)`.**
  - Set the group's title to `"Access to \(place)"`.
  - Replace the bare `Button("Pair a Mac…")` with a `SettingRow` titled "Give another Mac access", with the detail "A one-time link to paste into Relay on that Mac". Its control is `Button("Make Link…") { pairing = true }`, in the style the other rows' buttons use, carrying `.tourTarget("settings.pair")`.
  - Keep the `access.state == .on` condition. Drop the old `.help` text, since the row now says it.

- [ ] **Step 2: Retitle the sheet** to `"Give another Mac access to \(hostName)"`. Leave its body text as it is.

- [ ] **Step 3: Update the other mentions.**
  - **SetupWindow's subtitle:** it must name Make Link…. It must not say the link comes only from the host, because any Mac already using that host can make one. Example: "Paste the link from Make Link…, in Relay's Settings on a Mac that already uses it."
  - **SetupTour's two captions and PairingLink's comment:** name Settings › Access › Make Link….
  - **README.md:** the same steps, in the new words.

- [ ] **Step 4: Verify.**
  - `swift build 2>&1 | grep -c "warning:"`: expect 0 new warnings.
  - `swift test`: expect all passing, with the same count as on main.

- [ ] **Step 5: Render.** Follow the recipe in `/Users/someone/Developer/relay/.superpowers/sdd/2026-11-26-relay-on-remote-control/chat-notify-report.md` ("Renders": `scripts/mock-host.py`, a sandboxed trial, `RELAY_FOR_MAC_CAPTURE=settings`, DevelopmentSnapshots). Save, light and dark:
  - the remote host's page with remote access on;
  - the same page with remote access not on, if the mock host can show it;
  - the pairing sheet.

  Check each render against Review Focus 1–4 by eye.

- [ ] **Step 6: Commit** with a message in the repo's style: a subject line, a blank line, the body, and the co-author line.
