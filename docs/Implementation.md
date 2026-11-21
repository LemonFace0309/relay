# Implementation

1. Build and test the credential-free Python engine: private persistence, account discovery, shared state, passive usage, account selection, exact-session locks and CLI argument handling.
2. Implement the PTY supervisor and official hooks. Test full switching sequences with a fake CLI, including all-accounts-exhausted and exit paths.
3. Build a native SwiftUI/AppKit menu bar app, bundled launcher, account onboarding, freshness and error states, preferences and project launch.
4. Run core and integration tests, compile the app, inspect real native rendering and fix defects. Review account isolation and restart safety.
5. Package the app and source, launch locally, and document the exact verification performed and remaining live-account validation.

User authorization is the request to build and test the complete app. Routine design and implementation decisions are made here and are reviewable in the delivered source. No separate design approval is needed.
