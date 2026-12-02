# Email (IMAP/SMTP) — setup and troubleshooting

邮件向导 2026-09-20 第二单（设计 §4.4「7 字段 → 1 步」）。邮件是**单向**连接器：它能发信、
能读已有邮件，但**对方的回复进的是你的邮件应用，不进这里**。这一条在向导里、在连接器列表里、
在 `kdna-work-home connectors show email` 里都写着同一句话（来自描述符 `one_way_note`）；
补齐双向邮件是另一个单子。

它**不在** Settings ▸ 渠道 那一页：那一页只放能对话的渠道（`channels=True & two_way=True`），
一封只能发的邮箱出现在那里才是假入口。它的入口是 **连接器 ▸ Email (IMAP) ▸ 连接**。

## Connect — 地址 + 应用专用密码，两步

1. 填**邮箱地址**。Gmail / Outlook（outlook.com、hotmail、live）/ iCloud（icloud.com、me.com、
   mac.com）/ 163、126、yeah.net / QQ、foxmail / Fastmail / Yahoo / AOL / Zoho / GMX / 新浪 /
   搜狐 这些域，IMAP 与 SMTP 服务器**自动填**（表在 `coworker/connectors/email_tools.py` 的
   `_PRESETS`），向导只显示这一行事实，不需要你去查。
2. 生成**应用专用密码**并粘进来。Gmail：myaccount.google.com/apppasswords（要先开两步验证）；
   iCloud：account.apple.com → 登录与安全 → App 专用密码。

点「连接」时服务端做的是**真的登录**：IMAP 登录并只读打开 INBOX，再用 SMTP 登录一次。两个都
通过才算连上，回显的身份是邮箱地址 + INBOX 里的邮件数。

### 认不出的域：展开的是空字段，不是编一个服务器

企业自建域（Microsoft 365 / Google Workspace 的自定义域、腾讯企业邮、Exchange 等）从地址本身
看不出服务器在哪，所以向导会**自动展开高级选项**，把 IMAP/SMTP host 和 port 交给用户，
并给出常见企业邮箱的托管地址：

* Microsoft 365 → `outlook.office365.com:993` / `smtp.office365.com:587`
* Google Workspace → `imap.gmail.com:993` / `smtp.gmail.com:587`
* 腾讯企业邮 → `imap.exmail.qq.com:993` / `smtp.exmail.qq.com:465`

**不会发生的事**：我们不会替一个没认出来的域猜 `imap.<domain>`，也不会拿上一次的服务器顶上
（那样等于向一台陌生的服务器发登录尝试）。唯一的例外是**地址自己说明了服务器**的域后缀——
`*@<tenant>.onmicrosoft.com` 一定在 Microsoft 365 上，这一条是确定的，所以它自动填。

## CLI（同一份字段，同一句话）

```bash
kdna-work-home connectors show email --set address=me@163.com
# email — Email (IMAP)
#   honest: Send only: this mailbox can send mail and read what is already there, but replies come
#           to your inbox in the mail app, not here. Two-way mail is a separate order.
#   required:
#     address        Email address
#     app_password   App password — Gmail/iCloud: generate an app password (requires 2-step
#                    verification). Not your account password.
#   advanced (folded in the wizard — only needed when the service cannot be detected):
#     display_name / imap_host / imap_port / smtp_host / smtp_port
#   auto-fill: detected
#     imap_host      imap.163.com
#     imap_port      993
#     smtp_host      smtp.163.com
#     smtp_port      465
#     Servers detected for 163.com: imap.163.com:993 (IMAP) and smtp.163.com:465 (SMTP). Nothing to look up.

kdna-work-home connectors show email --set address=me@my-company.example
#   auto-fill: nothing detected
#     No server preset for this domain — fill in the IMAP and SMTP hosts. Common enterprise
#     mailboxes: Microsoft 365 → outlook.office365.com:993 / smtp.office365.com:587 · Google
#     Workspace → imap.gmail.com:993 / smtp.gmail.com:587.
```

`connectors show` 打的就是桌面向导渲染的那一份（`coworker/connectors/setup_form.py`）：
必填、折叠、自动识别、诚实标注四处都在同一个来源里，`tests/test_email_setup_form.py` 断言
两端的字段集合逐字相同。

## Troubleshooting

| 症状 | 含义 / 下一步 |
|---|---|
| 连接报 `no server preset for '<domain>'` | 这个域我们没认出来。展开高级选项填 IMAP/SMTP（上面给了企业邮箱常见值），或者换用有预设的域。 |
| IMAP check failed: … authentication failed | 密码不是**应用专用密码**（或两步验证没开）。Gmail/iCloud 的账号密码一定不行。 |
| IMAP check failed: connection refused / timed out | 服务器地址或端口不对，或者网络/代理挡住了 993。 |
| SMTP check failed: … | IMAP 通了但发信被拒：多半是组织管理员关掉了 SMTP 或应用密码（Google Workspace / Microsoft 365 常见）。 |
| 连上了，但收不到回复 | 预期行为：邮件是单向的。回复进你的邮件应用。 |
| 发送时说只能发 | 同上，见本页第一段。 |
