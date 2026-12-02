#!/usr/bin/env bash
# Local rehearsal of the CI `visual` job on alternate ports (18766/1421),
# so it never clashes with the developer's running 18765/1420 servers.
set -e
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

rm -rf /tmp/kdna-ci-rehearsal && mkdir -p /tmp/kdna-ci-rehearsal
export COWORKER_API_TOKEN="ci-visual-check-token"

nohup .venv/bin/kdna-work-server --cwd /tmp/kdna-ci-rehearsal --port 18766 > /tmp/rehearse-backend.log 2>&1 &
BACKEND_PID=$!

cd kdna-work/surfaces/gui
VITE_COWORKER_HTTP="http://127.0.0.1:18766" \
VITE_COWORKER_WS="ws://127.0.0.1:18766" \
VITE_COWORKER_API_TOKEN="ci-visual-check-token" \
  nohup npx vite --port 1421 --strictPort > /tmp/rehearse-vite.log 2>&1 &
VITE_PID=$!

cleanup() { kill "$BACKEND_PID" "$VITE_PID" 2>/dev/null || true; }
trap cleanup EXIT

for i in $(seq 1 60); do
  curl -sf -H "X-Kdna-Work-Token: $COWORKER_API_TOKEN" http://127.0.0.1:18766/v1/health > /dev/null 2>&1 && break
  sleep 1
done
for i in $(seq 1 60); do
  curl -sf http://localhost:1421/ > /dev/null 2>&1 && break
  sleep 1
done
curl -sf -H "X-Kdna-Work-Token: $COWORKER_API_TOKEN" http://127.0.0.1:18766/v1/health > /dev/null || { echo "BACKEND FAILED"; cat /tmp/rehearse-backend.log; exit 1; }
curl -sf http://localhost:1421/ > /dev/null || { echo "VITE FAILED"; cat /tmp/rehearse-vite.log; exit 1; }
echo "backend + vite up on 18766/1421"

# The three gates run from the repo root (they resolve the GUI package and write their own
# artifact dirs relative to it) — the vite start above leaves the shell inside the GUI package,
# which is why this line exists.
cd "$REPO_ROOT"

echo "── visual check ──"
GUI_URL="http://localhost:1421" node scripts/gui_visual_check.cjs
echo "── a11y check (axe-core) ──"
GUI_URL="http://localhost:1421" AUDIT_WORKSPACE="/tmp/kdna-ci-rehearsal" node scripts/gui_axe_audit.cjs
echo "── journey check ──"
GUI_URL="http://localhost:1421" BACKEND_URL="http://127.0.0.1:18766" BACKEND_TOKEN="ci-visual-check-token" node scripts/gui_journey_check.cjs
echo "REHEARSAL PASSED"
