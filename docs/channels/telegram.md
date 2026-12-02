# Telegram — setup and troubleshooting

渠道面 2026-09-20. Telegram is the fastest channel to connect: **one field**, no app console, no
OAuth, no server to deploy. It is the one the product recommends first.

## Connect (Settings ▸ 渠道 ▸ Telegram ▸ 连接)

1. Open Telegram and message **@BotFather** (https://t.me/BotFather).
2. Send `/newbot`, pick a name and a username.
3. Copy the HTTP API token it prints and paste it into the one field. Press Enter.

That is the whole wizard. Everything it needs is a descriptor field
(`coworker/connectors/descriptors.py`), and Connect validates the token with a real
`getMe` call — the light only goes green on an answer from Telegram.

## Who may command the bot (the allow-list)

**The default is minimal exposure.** After connecting, the allow-list is EMPTY, and the first
person who messages the bot **in a private chat** is recorded as the only allowed user; their
message is delivered (they do not have to send it twice). From that moment on:

* a second stranger's message is parked under Inbox ▸ Configure ▸ Unrouted (visible, not
  delivered) — never auto-allowed;
* a **group** message is not a way to claim the bot (it is parked like any other stranger);
* learning happens **at most once per connection**: after it, the allow-list is the owner's to
  edit by hand. Removing the last allowed user does not re-open the bot to the next stranger —
  reconnect the channel if you deliberately want a fresh first contact;
* a managed relay install never learns this way (it authorizes through the installer's OAuth
  identity).

Manual control stays available in the folded **Advanced options** block of the wizard (a
comma-separated list of ids) and in the Connectors page's allow-list. To revoke someone:
Connectors ▸ Telegram ▸ the person's chip ▸ remove (the same `disallow_user` path).

## 试聊 (verify it for real)

"Configured" is not "works". The surface's 发一条测试消息 sends a real message through the same
`send_message` sender the agent uses. Telegram can only be messaged once there is a conversation
to send into, so before anyone has talked to the bot the action says exactly that
(`no_contact`) instead of failing mysteriously — open the bot, send one line, then try again.
The same applied to the CLI: `kdna-work-home channels test-message telegram`.

## Troubleshooting

| Symptom | Named reason | What it means / what to do |
|---|---|---|
| 测试连接 says the service rejected the token | `invalid_token` | The token is wrong or was revoked in BotFather. Copy a fresh one at https://t.me/BotFather and paste that instead (the field masks it). |
| 测试连接 says the token lacks a permission | `missing_permission` | A valid token the service refuses to use for this call. Check the bot was not restricted/blocked; re-issue the token. |
| 测试连接 says the service could not be reached | `unreachable` | Network, DNS or a timeout. Check the machine's connection and whether a proxy is required. |
| 试聊 replies "not with the service's own response" | `bad_response` | Something answered that is not Telegram (a proxy, a captive portal, a wrong API base). Nothing was sent. |
| 试聊 says nobody has messaged the channel yet | `no_contact` | Expected on a fresh bot: open `https://t.me/<your-bot>`, send one line, retry. |
| Nothing arrives in the desktop when you DM the bot | — | Check the channel row's light: 需要重连 means the last real check failed. Also check Inbox ▸ Configure ▸ Unrouted — a parked stranger is listed there, deliberately. |
| The bot ignores a group chat | — | By design: group messages are not a way to become the allowed user; they are parked. |

### The two shapes a bad token really comes back as

Telegram answers a token it will not honour with a **status code** plus its own description, and
the surface names the cause from those — not from the description (渠道面 2026-09-20 第二单):

| What Telegram sent | What you see |
|---|---|
| `HTTP 404` + `{"ok":false,"error_code":404,"description":"Not Found"}` — a token that is not even shaped like `<digits>:<secret>` (e.g. `bad-token`) | `invalid_token` + "the service rejected the token … copy a fresh one at https://t.me/BotFather and paste that instead". `Not Found` is printed after it as `服务端原文（供排查）` / "the service said (raw, for support)" — never as the message. |
| `HTTP 401` + `{"ok":false,"error_code":401,"description":"Unauthorized"}` — well-formed but unknown/revoked | the same `invalid_token`, same next step. |
| `HTTP 403` + `Forbidden: …` — the bot lost its place (kicked, blocked, no rights) | `missing_permission`. |
| A timeout, DNS failure or refused connection — no HTTP status at all | `unreachable`. |
| A page that is not Telegram's own JSON (proxy, captive portal) | `bad_response`. |

Only when none of those shapes match does the surface fall back to `unknown`, and then it says
which status it got: "the service answered HTTP `<status>` with no readable reason". Both
surfaces use the same classifier, the same codes and the same sentences: the light
(`需要重连 · <code>`), 测试连接, 发一条测试消息 and `kdna-work-home channels …`.

Reproduce the 404 shape with no credentials at all:

```bash
COWORKER_STATE_DIR=$(mktemp -d) kdna-work-home channels add telegram --token bad-token
# telegram: the service rejected the token — it is wrong or has been revoked. Copy a fresh one
#           at https://t.me/BotFather and paste that instead [invalid_token]
#   service said (raw, for support): Not Found
```

## Isolated testing (no account, no token, no network)

`TELEGRAM_API_URL` redirects **every** Telegram call — connect validation, probe, outbound sends
and the inbound long-poll — to a local double, exactly like `SLACK_API_URL` does for Slack:

```bash
python -m coworker.testing.fake_telegram --port 8911      # the double
export TELEGRAM_API_URL=http://127.0.0.1:8911/bot         # before starting kdna-work-server
```

`tests/test_channels_e2e.py` drives the whole round trip that way: connect → probe → first
private message (learned) → desktop inbox → 试聊 → reply → desktop reply → the channel receives
it. See `coworker/testing/fake_telegram/server.py`.
