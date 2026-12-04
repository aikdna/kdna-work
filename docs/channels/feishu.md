# Feishu / Lark — setup and troubleshooting

KDNA Work connects to Feishu (`open.feishu.cn`) and Lark (`open.larksuite.com`) over the official **WebSocket Long Connection** (`长连接`). **No public IP, no reverse proxy, and no webhook server are required.**

## 3-step setup (Settings ▸ Channels ▸ Feishu / Lark)

1. **Create a Custom App**
   Open the [Feishu Open Platform](https://open.feishu.cn/app) (or Lark Developer Console), click **Create Custom App**, and enable the **Bot** capability.
2. **Enable Long Connection & Event Subscription**
   Under **Events & Callbacks → Event Configuration**, choose **Receive events through persistent connection (长连接 / WebSocket)**, and subscribe to `im.message.receive_v1` (plus `im:message` / `im:message:send_as_bot` / `im:resource` permissions for text, cards, and file delivery). Publish a version of the app so your workspace can message the bot.
3. **Paste App ID & App Secret**
   Copy **App ID** and **App Secret** from **Credentials & Basic Info** into KDNA Work Desktop (**Settings ▸ Channels ▸ Feishu / Lark ▸ Connect**). For international Lark workspaces, unfold **Advanced** and set **Platform domain** to `lark`.

Connect validates credentials against the live Feishu/Lark API (`tenant_access_token` + `bot/v3/info`) before turning green.

## First contact & 8-character pairing code

By default, every IM channel starts in **Pairing mode** (`dm_policy = "pairing"`):

1. Open a direct message with your Feishu/Lark bot and send any greeting.
2. The bot does **not** auto-trust unknown senders. Instead, it parks your message and replies once with an 8-character pairing code (`XXXX-XXXX`, valid for 15 minutes).
3. Open **KDNA Work Desktop ▸ Settings ▸ Channels**, verify the sender and code, and click **Approve Pairing**.
4. Your Feishu identity is added to `allowed_users`, your parked message is delivered immediately to your Super Assistant, and future DMs flow directly.

Additional contacts remain isolated in per-peer sessions so they never mix into your private Super Assistant conversation.

## Approval cards & file sharing

- **Consequential actions (`EXEC` / `WRITE_LOCAL` / `EGRESS`)** triggered from a Feishu DM remain strictly approval-gated. KDNA Work sends an approval card to your Feishu chat with `[ow:<id>]` instructions — reply `批准 [ow:<id>]` (or `approve [ow:<id>]`) to approve, or `拒绝 [ow:<id>]` (or `deny [ow:<id>]`) to deny. Only verified approval owners can resolve an item.
- **Files & images**: the `send_file` tool uploads images and documents directly into the Feishu chat or thread.

## Sleep / wake recovery

When your Mac sleeps (lid closed), the desktop cannot receive messages. On wake, KDNA Work automatically calls `/v1/channels/wake` to re-establish the Feishu WebSocket Long Connection and perform a bounded 30-minute deduplicated check for missed DM messages.

## Troubleshooting

| Symptom | Named reason | What to do |
|---|---|---|
| Test connection says credentials rejected | `invalid_token` | Verify App ID and App Secret under **Credentials & Basic Info**, and confirm whether your tenant uses `feishu` or `lark`. |
| Test connection or send says permission missing | `missing_permission` | Grant `im:message` / `im:message:send_as_bot` / `im:resource`, then **publish a new app version** in the developer console. |
| Bot connects but does not receive messages | — | Confirm **Persistent connection (长连接)** is selected in **Events & Callbacks**, `im.message.receive_v1` is subscribed, and the app version is published. |
| Service unreachable | `unreachable` | Check local network / DNS / proxy access to `open.feishu.cn` or `open.larksuite.com`. |
| A sender's DM does not reach your assistant | — | Check **Pending Pairings** at the top of **Settings ▸ Channels** — unknown senders are never silently trusted. |
