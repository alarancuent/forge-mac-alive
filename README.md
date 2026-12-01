# forge Mac alive watch

A dead-man's switch for one Mac (the forge production Mac). The Mac commits
`alive/mac.json` every 5 minutes; the workflow `.github/workflows/mac-alive-watch.yml` checks it
every 30 minutes and sends one Telegram message when it is more than 15 minutes old, and one
when it is fresh again. `alive/watch-state.json` holds the watcher's state (written only when
it changes).

The source of these files is forge-core `tools/mac-watch/public-repo/` (ADR-0049). Change them
there and copy them here again.

Public on purpose: Actions minutes are free in a public repository. What is public: the times
the Mac was alive. Nothing else is written here. Secrets (`TELEGRAM_BOT_TOKEN`,
`TELEGRAM_CHAT_ID`) are repository secrets and are never printed.
