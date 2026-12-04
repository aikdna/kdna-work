# Telegram — setup and troubleshooting

Telegram is built directly into KDNA Work using a native pure-`httpx` long-polling client (`getUpdates`) — **zero public IP, zero webhook server, and full two-way support in official desktop/DMG builds**.

## Connect (Settings ▸ Channels ▸ Telegram ▸ Connect)

1. Open Telegram and message **[@BotFather](https://t.me/BotFather)**.
2. Send `/newbot`, pick a display name and a username ending in `bot`.
3. Copy the HTTP API token it prints and paste it into **Bot token**.
4. *(Optional, folded under Advanced)* If your network requires a proxy to reach `api.telegram.org`, fill in **Proxy URL** (e.g. `http://127.0.0.1:7890` or `socks5://127.0.0.1:1080`).

Connect validates the token with a real `getMe` call — the status indicator only turns green after Telegram answers.

## First contact & 8-character pairing code

**Default security policy is `dm_policy = "pairing"` (no silent auto-trust):**

1. Open a private chat with your bot and send any message.
2. Because the sender is not yet on `allowed_users`, the bot parks the message and replies **once** with an 8-character pairing code (`XXXX-XXXX`, valid for 15 minutes).
3. In **KDNA Work Desktop ▸ Settings ▸ Channels**, inspect the pending pairing card (sender name, message preview, and code) and click **Approve Pairing**.
4. Once approved, your Telegram user ID is added to `allowed_users`, the parked message is delivered immediately to your Super Assistant, and future DMs continue seamlessly.

Other details:

- Group messages are never a way to claim ownership of the bot. In groups where the bot is added, `@your_bot_username` mentions or direct replies to the bot are recognized cleanly.
- If multiple allowlisted contacts message the bot, non-primary peers are automatically scoped to isolated per-peer sessions so they never bleed into your private Super Assistant thread.
- Passive Soul KDNA extraction is **disabled by default** on external channels (`allow_soul_extraction = false`) and you can mute local Soul injection per channel (`soul_policy = "mute_soul"`).

## Inline keyboard approvals & file sharing

- **Approval prompts (`EXEC` / `WRITE_LOCAL` / `EGRESS`)** mirror to Telegram with native Inline Keyboard **批准 / 拒绝** buttons. Only verified `allowed_users` / approval owners can resolve them; unauthorized clicks receive a rejection notice.
- **File uploads**: the `send_file` tool delivers PDFs, images, spreadsheets, and other workspace deliverables directly via Telegram `sendDocument`.

## Test message (verify it for real)

"Configured" is not "works". **Send test message** sends a real `sendMessage` call through the same outbound sender the agent uses. Telegram can only be messaged once there is a known chat handle, so before anyone has messaged the bot it reports `no_contact` cleanly instead of failing mysteriously.

CLI equivalent: `kdna-work-home channels test-message telegram`.

## Sleep / wake recovery

When your Mac wakes from sleep, KDNA Work automatically calls `/v1/channels/wake`, which drops stale long-poll sockets while preserving the in-memory `offset`, immediately resumes polling, and backfills recent missed updates (bounded to 30 minutes and deduplicated).

## Troubleshooting

| Symptom | Named reason | What it means / what to do |
|---|---|---|
| Test connection says the service rejected the token | `invalid_token` | The token is wrong or was revoked in BotFather. Copy a fresh one at https://t.me/BotFather and paste it in. |
| Test connection says the token lacks a permission | `missing_permission` | A valid token the service refuses to use for this call (bot kicked, blocked, or restricted). |
| Test connection says the service could not be reached | `unreachable` | Network, DNS, or timeout. Check internet connectivity or set **Proxy URL** under Advanced. |
| Test message replies "not with the service's own response" | `bad_response` | Something answered that is not Telegram (proxy, captive portal, or wrong API base). Nothing was sent. |
| Test message says nobody has messaged the channel yet | `no_contact` | Expected on a fresh bot: message `https://t.me/<your-bot>` once, approve the pairing code, then retry. |
| Nothing arrives in the desktop when you DM the bot | — | Check **Pending Pairings** at the top of **Settings ▸ Channels**, or verify the channel indicator is not showing **Needs reconnect**. |

## Isolated testing (no account, no token, no network)

`TELEGRAM_API_URL` redirects **every** Telegram call — connect validation, probe, outbound sends (`sendMessage`/`sendDocument`), and the pure-`httpx` `getUpdates` long-poll — to a local double:

```bash
python -m coworker.testing.fake_telegram --port 8911
export TELEGRAM_API_URL=http://127.0.0.1:8911/bot
```

`tests/test_channels_e2e.py` exercises the full round trip (connect → probe → 8-char pairing code → approve & deliver → test message → two-way reply) against `coworker/testing/fake_telegram/server.py`.
