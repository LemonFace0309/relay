# Native Remote Control

Relay uses each Claude Desktop profile's existing sign-in. A conversation stays
with that account on Claude's web and mobile apps. Switch accounts and
conversations on the phone as needed. Relay does not combine remote identities.

## Verified preference locations

| Scope | File | Key |
| --- | --- | --- |
| Claude Code user default | `<configDir>/settings.json` | `remoteControlAtStartup` (Boolean) |
| Desktop profile default | `<desktopProfileDir>/claude_desktop_config.json` | `preferences.ccRemoteControlDefaultEnabled` (Boolean; null/unset inherits) |

The [Remote Control documentation](https://code.claude.com/docs/en/remote-control#enable-remote-control-for-all-sessions)
documents automatic connection and the CLI setting. The
[settings reference](https://code.claude.com/docs/en/settings-reference#remotecontrolatstartup)
also describes the legacy `.claude.json` fallback. Relay reads that fallback but
writes the current user setting. Existing shared settings symlinks are retained.

The [Desktop documentation](https://code.claude.com/docs/en/desktop#control-which-sessions-appear-on-your-other-devices)
documents Settings > Code > **Connect new sessions to Remote Control**. An
explicit Desktop choice takes precedence over the CLI default. Changing a
default does not disconnect an existing session. Eligibility and organization
policy are enforced by Claude; Relay does not override them.

The Desktop storage key is an implementation detail verified for **6.6395.1**:

- `index.chunk-CdNQOBru.js`: `connect_new_sessions_to_remote_control` reads and
  applies `ccRemoteControlDefaultEnabled` through Claude's preference API.
- `index.chunk-CEv0BLqc.js`: that API reads `B_().preferences`; `B_` loads
  `claude_desktop_config.json` in Electron's `userData` directory. Its schema
  accepts a nullable Boolean for this key.
- `index.chunk-DzqvMady.js`: the explicit preference is checked before settings.
- `index.chunk-Cm90_SGp.js` and `index.chunk-Crz2DP5I.js`: `bridgeSessionIds`
  survive persistence and disconnection, so they cannot prove a live connection.

The inspected main chunk was byte-for-byte checked against
`/Applications/Claude.app/Contents/Resources/app.asar` on 2026-11-19. Extracted
reference files are under `work/research/claude6-build` in this workspace.

## Integration

`Engine/remote_access.py` exposes:

1. `configure(store, enabled)`: refresh Desktop process ownership first. Saves
   Relay's versioned `remoteAccess` default and applies supported preferences.
   Running Desktop profiles are left for their native Settings UI; inspect each
   `desktopNeedsUI` result. Unsupported app versions also require the native UI.
   Files are preflighted, preserved on invalid input, and replaced individually
   atomically. A filesystem failure may need a retry.
2. `provision_account(store, account_id)`: call after creating a Desktop profile,
   before opening it, to apply the saved default to future accounts. It creates
   no sign-in metadata and copies no credentials.
3. `status(store, account_id=None)`: sanitized settings and runtime state. It
   never returns remote URLs, bridge IDs, or raw account configurations.
4. `record_observation(store, account_id, session_id=..., pid=...,
   enabled=<Boolean or None>, connecting=False)`: after normal native account
   observation, supply the selected local conversation's Remote Control switch
   from its Environment card. `None` clears a reading when the switch is absent
   or ambiguous. The process, native account, selected session, and timestamp
   bind the evidence. The optional `now` argument is an internal test clock;
   never accept it from an external observation payload.
5. `assert_handoff_safe(store, source_id)`: call immediately before preparing a
   handoff and again before retiring its source. A verified off reading no more
   than five seconds old is required. On, connecting, stale, restarted, changed,
   or unobserved sessions block handoff. Keep the source open on a block.

Read the native switch again before the final handoff check. A cached off value
must never authorize stopping a session that connected remotely during import.
Saved session metadata and default preferences cannot substitute for this check.

## Validation boundary

The unit tests use temporary profiles and the test process only. They cover
configuration integrity, future accounts, separate preferences, sanitized
status, and handoff protection. No real remote server or connection was started
for these tests. A phone session, account eligibility, and cross-device message
delivery require separate native validation; `phoneVerified` remains false.

Native validation separately reads both real profiles' Code preferences and the
selected conversation's Environment switch. The handoff disconnect/reconnect and
failure recovery paths use those actual controls. A visible native switch still
does not establish that a particular phone received or sent a message; record that
device check separately in the verification manifest.
