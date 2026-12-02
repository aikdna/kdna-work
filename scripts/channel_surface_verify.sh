#!/usr/bin/env bash
# 渠道面手验 harness (2026-09-20) — configure a channel BY HAND, from scratch, safely.
#
# Starts three things that are NOT the owner's dev instance and NOT the owner's state:
#
#   * FakeTelegram  (in-process Bot API double, no network, no real bot token)
#   * kdna-work-server (its own port, COWORKER_STATE_DIR=$(mktemp -d), --cwd a temp workspace)
#   * vite           (its own port, pointed at that backend)
#
# then prints the URL to open and the two curl commands that play the OTHER side of the
# conversation (the human in Telegram). Ctrl-C stops all three and leaves your ~/.kdnawork and the
# 1420/8765 dev instance untouched.
#
# Usage:  bash scripts/channel_surface_verify.sh
# Ports:  BACKEND_PORT=18893 VITE_PORT=1445 FAKE_PORT=8915 (override with env)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND_PORT="${BACKEND_PORT:-18893}"
VITE_PORT="${VITE_PORT:-1445}"
FAKE_PORT="${FAKE_PORT:-8915}"
API_TOKEN="${COWORKER_API_TOKEN:-channel-verify-local}"

STATE="$(mktemp -d /tmp/kdna-channel-verify-XXXXXX)"
WS="$STATE/workspace"
mkdir -p "$WS"
export COWORKER_STATE_DIR="$STATE/state"
export TELEGRAM_API_URL="http://127.0.0.1:$FAKE_PORT/bot"
export COWORKER_API_TOKEN="$API_TOKEN"

cleanup() {
  kill "${FAKE_PID:-0}" "${BACKEND_PID:-0}" "${VITE_PID:-0}" 2>/dev/null || true
  echo
  echo "stopped. state was: $STATE (delete it yourself when you are done)"
}
trap cleanup EXIT INT TERM

echo "── 渠道面手验 harness ─────────────────────────────────────────────"
echo "state dir : $STATE   (COWORKER_STATE_DIR — your ~/.kdnawork is untouched)"
echo "telegram  : the in-process double on 127.0.0.1:$FAKE_PORT (TELEGRAM_API_URL is exported)"
echo "backend   : 127.0.0.1:$BACKEND_PORT"
echo "vite      : http://localhost:$VITE_PORT"
echo

( cd "$ROOT/kdna-work" && exec "$ROOT/.venv/bin/python" -m coworker.testing.fake_telegram --port "$FAKE_PORT" ) >"$STATE/fake.log" 2>&1 &
FAKE_PID=$!
for _ in $(seq 1 60); do curl -sf "http://127.0.0.1:$FAKE_PORT/health" >/dev/null 2>&1 && break; sleep 0.5; done

( cd "$ROOT/kdna-work" && exec "$ROOT/.venv/bin/kdna-work-server" --cwd "$WS" --port "$BACKEND_PORT" ) >"$STATE/backend.log" 2>&1 &
BACKEND_PID=$!
for _ in $(seq 1 60); do
  curl -sf -H "X-Kdna-Work-Token: $API_TOKEN" "http://127.0.0.1:$BACKEND_PORT/v1/health" >/dev/null 2>&1 && break
  sleep 0.5
done

( cd "$ROOT/kdna-work/surfaces/gui" && \
  VITE_COWORKER_HTTP="http://127.0.0.1:$BACKEND_PORT" \
  VITE_COWORKER_WS="ws://127.0.0.1:$BACKEND_PORT" \
  VITE_COWORKER_API_TOKEN="$API_TOKEN" \
  exec npx vite --port "$VITE_PORT" --strictPort ) >"$STATE/vite.log" 2>&1 &
VITE_PID=$!
for _ in $(seq 1 120); do curl -sf "http://localhost:$VITE_PORT/" >/dev/null 2>&1 && break; sleep 0.5; done

curl -sf -H "X-Kdna-Work-Token: $API_TOKEN" "http://127.0.0.1:$BACKEND_PORT/v1/health" >/dev/null \
  || { echo "backend failed:"; tail -20 "$STATE/backend.log"; exit 1; }
curl -sf "http://localhost:$VITE_PORT/" >/dev/null \
  || { echo "vite failed:"; tail -20 "$STATE/vite.log"; exit 1; }

echo "── the channel surface, as the API sees it (nothing connected yet) ──"
curl -s -H "X-Kdna-Work-Token: $API_TOKEN" "http://127.0.0.1:$BACKEND_PORT/v1/channels" | python3 -c "
import json, sys
d = json.load(sys.stdin)
for c in d['channels']:
    print('  %-9s %-22s required=%s' % (c['title'], c['status'], [f['key'] for f in c['required_fields']]))
print('  not supported:', ', '.join('%s(%s)' % (u['label'], u['reason']) for u in d['unsupported']))
"
echo
echo "── what to do ────────────────────────────────────────────────────"
cat <<EOF
1. Open http://localhost:$VITE_PORT/ → 账号行 ▸ 设置 ▸ 渠道.
2. Click 连接 on Telegram. Paste ANY token (e.g. TESTTOKEN-123 — the double accepts it) and press
   Enter. The light must go green on the double's own getMe answer.
3. 试聊 before anyone has talked to the bot returns an honest "nobody has messaged this channel
   yet" — that is the designed answer, not a failure.
4. Play the human in Telegram (this is the FIRST PRIVATE MESSAGE — it is what makes you the only
   allowed user):

     curl -s -X POST http://127.0.0.1:$FAKE_PORT/control/inbound \\
       -H 'content-type: application/json' \\
       -d '{"chat_id":"555","user_id":"777","name":"Alice","text":"hello from telegram","chat_type":"private"}'

5. Click 发一条测试消息 again → it must report "sent to telegram:555".
     curl -s http://127.0.0.1:$FAKE_PORT/control/outbound    # what really went out

   Negative controls worth trying:
     · a stranger's DM  (user_id 888)  → parked, NOT learned (Inbox ▸ Configure ▸ Unrouted)
     · 断开 on the channel row, then 测试连接 → must be RED, named "not_connected"
     · connect a token starting with "bad" → the connect must be REFUSED, named "invalid_token"
       (the double answers that one the way the REAL API does: HTTP 404 + "Not Found")

   Same four verbs from a terminal (against THIS state dir):
     COWORKER_STATE_DIR=$STATE/state .venv/bin/python -m coworker.home.cli channels list
     COWORKER_STATE_DIR=$STATE/state .venv/bin/python -m coworker.home.cli channels probe telegram

6. 邮件向导 (第二单) — the same app, 连接器 ▸ Email (IMAP) ▸ 连接:
     · the wizard asks for TWO fields (address + app password); the other five are folded
       under 高级选项, and the first line says 只能发 (this mailbox cannot receive replies);
     · type me@163.com → "服务器已自动识别：IMAP imap.163.com:993 · SMTP smtp.163.com:465";
     · type me@my-company.example → the host/port block opens BY ITSELF, EMPTY (nothing is
       invented), with the common enterprise hosts printed above it.
   From a terminal, the same two negative controls (no mailbox, no network):
     .venv/bin/python -m coworker.home.cli connectors show email --set address=me@163.com
     .venv/bin/python -m coworker.home.cli connectors show email --set address=me@my-company.example

   Bad-token classification with NO credentials at all (real api.telegram.org):
     COWORKER_STATE_DIR=\$(mktemp -d) .venv/bin/python -m coworker.home.cli channels add telegram --token bad-token

Ctrl-C to stop everything.
EOF
wait
