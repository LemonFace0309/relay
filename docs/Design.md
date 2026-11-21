# Design

## Direction

Product: a menu bar switcher for one person’s Claude subscriptions.
Character: quiet, exact, native.
World: macOS system status panels.
Moment: usage figures and the successful move into the other account.
Signature: two aligned usage rows per account, with account identity in the menu bar.

The panel answers three questions: which account am I using, how much usage does each have, and where will this switch go?

## Structure

The first version spent visual weight on chrome. The revised panel measures 352 by 312 points with two accounts and normal controls, versus about 687 points tall before.

Removed: account cards, icon tiles, pill controls, large branding, connected-count subtitle, duplicate plan/freshness lines, reassurance text, dashed setup containers and ornamental dividers.

Retained: account names, in-use state, usage numbers, reset information and explicit actions. Plans appear only when different. Freshness and emails are available on hover and in account menus.

## Behavior

- Open activates the named account without moving a conversation.
- When newly shared history needs loading, that account’s Open action becomes Reload. It requests normal native Quit, reopens the same account and restores its selected saved conversation; new history never triggers an automatic restart.
- Open by default changes a preference without launching an app.
- Switch to [account] moves the saved conversation and names its destination.
- The effective automation toggle stays off until a verified move.
- Refresh reads live controls immediately. Background polling does not disable controls or clear errors.
- Handoff progress names its stage and can be cancelled before commit.
- Recovery returns to the permitted source. Two automatic failures pause automation.
- The footer holds feedback without moving controls.

## Material, type and motion

One system popover material. System fonts at 12 and 13 points. Tabular figures. Neutral gauges with percentages still conveying a limit. Native controls and focus rings use the user’s system accent.

No custom entrance, bar, hover or number animations. This frequently opened utility should settle immediately. Native feedback remains, with no custom motion required under Reduce Motion.

The popover opens without automatically focusing a control. Tab starts keyboard navigation with native focus rings intact.

## Independent review

Three fresh Claude Code sessions used Charles Unslop, Charles Polish, Emil Animations and Interface Craft. Two reviewed structure and interaction separately; the third directly refined the final UI. Their findings drove the redesign and behavior fixes. HANDOFF.md records their session IDs.

Previews cover light/dark, unknown, stale, empty, unconnected, permission, unverified, switching, limited and failed states. Sample data is labeled.
