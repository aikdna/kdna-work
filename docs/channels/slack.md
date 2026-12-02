# Slack — setup and troubleshooting

渠道面 2026-09-20. Slack is the second two-way channel. It is deliberately **not** the one the
product recommends first: the fastest path is the one-click managed install (needs cloud
sign-in), and the manual path needs a Slack app with Socket Mode, which is four fields of app
console work rather than one paste. Same page, same three actions (连接 / 测试连接 / 试聊) — only
the step count differs, and the wizard says so.

## Connect

**One click (managed relay).** Settings ▸ 渠道 ▸ Slack ▸ 连接 → 一键安装: sign in to kdna work
Cloud, then authorize the app in Slack. The install's OAuth identity is what authorizes the
channels it may answer in; each connected workspace carries its own allow-list.

**Manual (Socket Mode).** Two required fields, both from api.slack.com/apps:

1. Create an app from scratch, then Settings ▸ Socket Mode: enable it and generate an
   app-level token (`xapp-`) with `connections:write`.
2. Features ▸ Interactivity & Shortcuts: turn Interactivity ON (no Request URL needed in Socket
   Mode) — required for Approve/Deny buttons.
3. OAuth & Permissions: add `chat:write`, `files:write`, `app_mentions:read`, `im:history`,
   `channels:history`, `groups:history`, `users:read`, `channels:read`, `groups:read`.
4. Install to the workspace, copy the Bot User OAuth Token (`xoxb-`) — then paste both tokens.

The two instruction sets are the same descriptor fields the Connectors page uses; connect
validates the bot token with a real `auth.test` (relay mode: one per connected workspace).

## Who may talk to it

* **Managed relay:** the installer owns the install; per-workspace allow-lists live in
  Connectors ▸ Slack and are workspace-scoped (a `U…` only means something inside its team).
* **Manual Socket Mode:** the same first-contact rule as Telegram applies — the first person to
  DM the bot in a private conversation is recorded as the only allowed user, at most once per
  connection; everyone else is parked under Inbox ▸ Configure ▸ Unrouted.

## 试聊 (verify it for real)

发一条测试消息 sends a real `chat.postMessage` through the `send_message` sender. Slack has
channels, so a test message can go out as soon as the bot is in a conversation — unlike
Telegram, where the handle can only come from a real message (the surface says so rather than
guessing).

## Troubleshooting

| Symptom | Named reason | What it means / what to do |
|---|---|---|
| 测试连接 says the service rejected the token | `invalid_token` | `invalid_auth` / revoked / wrong install. Re-paste the bot token, or reinstall the workspace. |
| 测试连接 says a permission is missing | `missing_permission` | `missing_scope` or a token type the call refuses. Add the scopes listed above and reinstall (scope changes need a reinstall). |
| 测试连接 says the service could not be reached | `unreachable` | Network/DNS/timeout. |
| 试聊 answers `not_in_channel` | `send_failed` | Invite the bot to that channel, then retry. |
| The light says 需要重连 | — | The last real check failed for that profile/workspace — run 测试连接 and read the named reason. |
| A teammate's DM never arrives | — | They are parked, not lost: Inbox ▸ Configure ▸ Unrouted → allow (or allow-and-deliver). |

## Isolated testing

Slack has had an in-process double since the UI-Refresh work: `SLACK_API_URL` redirects both the
Web API and Socket Mode to `coworker/testing/fake_slack/` (no network, no tokens) — see
`tests/test_fake_slack.py` and `tests/test_ui_refresh_e2e.py`, whose docstrings carry the
harness spec. The channel surface's own gates are `tests/test_channels.py`
(catalog / probe / CLI) and `tests/test_channels_e2e.py` (the Telegram round trip).
