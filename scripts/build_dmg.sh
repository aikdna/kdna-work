#!/usr/bin/env bash
# kdna work — macOS DMG 构建脚本（onedir sidecar 合同）
#
# 合同依据 src-tauri/src/lib.rs 的 server_bin() 解析顺序：
#   生产路径 = Contents/Resources/sidecar/kdna-work-server（onedir 目录，
#   由 tauri.conf.json 的 bundle.resources["binaries/sidecar"] 装载）。
#
# 旧版脚本用 --onefile 打 kdna-work-server 放进 externalBin 槽位 —— 那是
# lib.rs 的 legacy 槽位且名字不对，打出来的 app 根本找不到 server。此版按
# 上游 packaging/kdna-work-server.spec（onedir）重建，与 lib.rs 一致。
#
# 前置条件: Python 3.10+ venv(.venv)、Node 20+、Rust (rustup)。原生 KDNA 包由
# kdna-work/packaging/prepare_kdna_native.py 生成，通过 COWORKER_KDNA_NATIVE_BUNDLE 传入。
# 使用 Xcode 命令行工具核实成品部署版本。安装运行需要 macOS 13.5 或更新版本。
# 用法: bash scripts/build_dmg.sh --native-bundle <已校验原生运行时目录> [--profile full|invitation]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PLATFORM="$ROOT/kdna-work"
GUI="$PLATFORM/surfaces/gui"
TAURI="$GUI/src-tauri"
VENV="$ROOT/.venv"
usage() {
  printf 'Usage: %s [--native-bundle PATH] [--profile full|invitation]\n' "$0" >&2
  exit 2
}
COWORKER_MACOS_PACKAGE_PROFILE="${COWORKER_MACOS_PACKAGE_PROFILE:-full}"
while [ "$#" -gt 0 ]; do
  [ "$#" -ge 2 ] && [ -n "$2" ] || usage
  case "$1" in
    --native-bundle) COWORKER_KDNA_NATIVE_BUNDLE="$2" ;;
    --profile) COWORKER_MACOS_PACKAGE_PROFILE="$2" ;;
    *) usage ;;
  esac
  shift 2
done
case "$COWORKER_MACOS_PACKAGE_PROFILE" in full|invitation) ;; *) usage ;; esac
export COWORKER_MACOS_PACKAGE_PROFILE
: "${COWORKER_KDNA_NATIVE_BUNDLE:?KDNA_NATIVE_BUNDLE_REQUIRED: prepare the pinned native runtime first}"
export COWORKER_KDNA_NATIVE_REQUIRED=1 COWORKER_KDNA_NATIVE_BUNDLE

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║     kdna work — macOS DMG 构建（onedir sidecar）              ║"
echo "╚══════════════════════════════════════════════════════════════╝"

check() { command -v "$1" &>/dev/null || { echo "✗ 缺少 $1。$2"; exit 1; }; }
[ -x "$VENV/bin/python3" ] || { echo "✗ 缺少 $VENV —— 先 bash scripts/setup_dev.sh"; exit 1; }
COWORKER_KDNA_NATIVE_BUNDLE="$("$VENV/bin/python3" "$PLATFORM/packaging/stage_kdna_native.py" \
  --verify-bundle "$COWORKER_KDNA_NATIVE_BUNDLE")"
check node  "请安装 Node 20+: brew install node"
check cargo "请安装 Rust: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
"$VENV/bin/pip" show pyinstaller >/dev/null 2>&1 || "$VENV/bin/pip" install --quiet pyinstaller
# typer：mcp.cli 在 import 时 sys.exit()（若缺失），PyInstaller 会中断 freeze。
"$VENV/bin/python3" -c "import typer" 2>/dev/null || "$VENV/bin/pip" install --quiet typer

TRIPLE="$(rustc -vV | sed -n 's/host: //p')"
echo "✓ 工具链 OK（host: ${TRIPLE}）"

# ─── 1. PyInstaller onedir sidecar ─────────────────────────────────────────
echo ""
echo "▶ [1/4] PyInstaller onedir sidecar（$COWORKER_MACOS_PACKAGE_PROFILE）..."
"$VENV/bin/pyinstaller" --noconfirm --clean \
  --distpath "$ROOT/.build/dist" --workpath "$ROOT/.build/work" \
  "$PLATFORM/packaging/kdna-work-server.spec"

# ─── 2. Stage 到 Tauri resources 槽位 ──────────────────────────────────────
echo ""
echo "▶ [2/4] stage sidecar → src-tauri/binaries/sidecar ..."
rm -rf "$TAURI/binaries/sidecar"
mkdir -p "$TAURI/binaries"
cp -RL "$ROOT/.build/dist/kdna-work-server" "$TAURI/binaries/sidecar"
if [ -n "$(find "$TAURI/binaries/sidecar" -type l | head -1)" ]; then
  echo "ERROR: sidecar 里有残留符号链接（tauri 会拍平成未签名副本）" >&2
  exit 1
fi
for forbidden in playwright pytest _pytest; do
  if [ -e "$TAURI/binaries/sidecar/_internal/$forbidden" ]; then
    echo "ERROR: sidecar 包含禁止打包的开发/浏览器驱动目录: _internal/$forbidden" >&2
    exit 1
  fi
done
NODE_BINS="$(find "$TAURI/binaries/sidecar" -type f -name "node" | sort)"
NODE_COUNT="$(printf '%s\n' "$NODE_BINS" | sed '/^$/d' | wc -l | tr -d ' ')"
if [ "$NODE_COUNT" -ne 1 ] || [ "$NODE_BINS" != "$TAURI/binaries/sidecar/_internal/kdna-native/bin/node" ]; then
  echo "ERROR: sidecar 中 Node.js 二进制必须恰好 1 个（_internal/kdna-native/bin/node），实际 ${NODE_COUNT} 个:" >&2
  printf '%s\n' "$NODE_BINS" >&2
  exit 1
fi

# 签名构建时：先由内向外逐签 sidecar 里的每个 Mach-O（notarization 硬要求：
# 每个二进制都必须 Developer ID + hardened runtime + secure timestamp）。
# 主可执行文件额外带 entitlements（disable-library-validation：PyInstaller
# 在运行时加载 python.org 签名的共享库，Team ID 不同）。
if [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  echo "  ✍ 逐签 sidecar 二进制（hardened runtime + timestamp）..."
  ENT="$TAURI/entitlements.plist"
  ENT_NODE="$TAURI/node-entitlements.plist"
  find "$TAURI/binaries/sidecar" -type f | while read -r f; do
    case "$f" in
      */kdna-native/bin/node)
        # V8 needs a JIT entitlement under hardened runtime; without it the
        # bundled Node dies at startup and every KDNA native call fails in the
        # signed app. Prove the signed binary can actually start here.
        codesign --force --options runtime --timestamp \
          --entitlements "$ENT_NODE" --sign "$APPLE_SIGNING_IDENTITY" "$f"
        "$f" -e 'process.exit(0)' || {
          echo "ERROR: signed kdna-native node cannot start (JIT entitlement missing?)" >&2
          exit 1
        }
        ;;
      *)
        if file "$f" | grep -q "Mach-O"; then
          codesign --force --options runtime --timestamp \
            --sign "$APPLE_SIGNING_IDENTITY" "$f"
        fi
        ;;
    esac
  done
  MAIN_BIN="$TAURI/binaries/sidecar/kdna-work-server"
  [ -f "$ENT" ] && codesign --force --options runtime --timestamp \
    --entitlements "$ENT" --sign "$APPLE_SIGNING_IDENTITY" "$MAIN_BIN"
  echo "  ✓ sidecar 签名完成"
fi

# 冒烟测试：冻结包必须能独立启动并应答 health。
SMOKE_PORT=19876
COWORKER_API_TOKEN=smoke "$TAURI/binaries/sidecar/kdna-work-server" --port $SMOKE_PORT >/tmp/kdna-smoke.log 2>&1 &
SMOKE_PID=$!
for i in $(seq 1 30); do
  curl -sf -H "X-Kdna-Work-Token: smoke" "http://127.0.0.1:$SMOKE_PORT/v1/health" >/dev/null 2>&1 && break
  sleep 1
done
if curl -sf -H "X-Kdna-Work-Token: smoke" "http://127.0.0.1:$SMOKE_PORT/v1/health" >/dev/null 2>&1; then
  echo "✓ sidecar 冒烟测试通过（frozen server 独立启动）"
else
  kill $SMOKE_PID 2>/dev/null || true
  echo "✗ sidecar 冒烟测试失败：" && tail -20 /tmp/kdna-smoke.log
  exit 1
fi
# KDNA 后端深度冒烟：冻结包里 Python Core 必须可用（editable 安装 shim
# 曾导致 PyInstaller 漏收 kdna 包，UI 红色报警"后端不可用"）。
KDNA_STATUS=$(curl -sf -H "X-Kdna-Work-Token: smoke" "http://127.0.0.1:$SMOKE_PORT/v1/kdna/status" 2>/dev/null || echo "{}")
if echo "$KDNA_STATUS" | grep -q '"available": *true'; then
  echo "✓ frozen KDNA Python Core 可用"
else
  kill $SMOKE_PID 2>/dev/null || true
  echo "✗ frozen KDNA Python Core 不可用：$KDNA_STATUS"
  exit 1
fi
kill $SMOKE_PID 2>/dev/null || true

# ─── 3. 前端 + Tauri ───────────────────────────────────────────────────────
echo ""
echo "▶ [3/4] npm build + cargo tauri build ..."
cd "$GUI"
npm run build
# 签名由环境变量 APPLE_SIGNING_IDENTITY 控制（Tauri 检测到即自动签名 + 硬化运行时）：
#   不设 = 未签名本地迭代构建；设置 = Developer ID 签名构建。
# 只产 .app；Tauri 自带 bundle_dmg.sh 用 Finder AppleScript，非交互会话会卡死/失败
# （与上游 packaging/build_dmg.sh 同一结论），DMG 交给第 4 步 hdiutil 包装。
if [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  echo "  ✍ 签名构建：$APPLE_SIGNING_IDENTITY"
else
  echo "  ○ 未签名构建（本地迭代）"
fi
if [ -x "$GUI/node_modules/.bin/tauri" ]; then
  "$GUI/node_modules/.bin/tauri" build --bundles app
else
  npm run tauri -- build --bundles app
fi

# ─── 4. hdiutil 包装 DMG + 收集产物 ────────────────────────────────────────
echo ""
echo "▶ [4/4] hdiutil 包装 DMG + 收集产物 ..."
BUNDLE_DIR="$TAURI/target/release/bundle"
OUT="$ROOT/dist"
mkdir -p "$OUT"
APP="$BUNDLE_DIR/macos/kdna work.app"
VERSION="$(node -p "require('$GUI/src-tauri/tauri.conf.json').version")"
TRIPLE="$(rustc -vV | sed -n 's/host: //p')"
DMG="$OUT/kdna work_${VERSION}_${TRIPLE}.dmg"
[ -d "$APP" ] || { echo "✗ 未找到 $APP"; exit 1; }

# 签名验证（签名构建时）：深度校验 + Gatekeeper 评估，失败即中断。
if [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  echo "  验证 .app 签名（codesign --deep --strict）..."
  codesign --verify --deep --strict --verbose=2 "$APP"
  codesign -dv "$APP" 2>&1 | grep -E "Identifier|TeamIdentifier|Authority" | head -4
fi

"$VENV/bin/python3" "$PLATFORM/packaging/smoke_kdna_native.py" \
  --app "$APP" \
  --reference "$COWORKER_KDNA_NATIVE_BUNDLE"
"$VENV/bin/python3" "$PLATFORM/packaging/check_macos_invitation.py" \
  --profile "$COWORKER_MACOS_PACKAGE_PROFILE" "$APP"
hdiutil create -volname "kdna work" -srcfolder "$APP" -ov -format UDZO "$DMG" >/dev/null
# DMG 本身也签名（分发时 Gatekeeper 友好）。
if [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  codesign --sign "$APPLE_SIGNING_IDENTITY" "$DMG"
  codesign --verify --verbose=2 "$DMG" && echo "  ✓ DMG 已签名并验证"
fi
echo "✓ DMG: $DMG"
cp -R "$APP" "$OUT/" 2>/dev/null || true

echo ""
echo "══════════════════════════════════════════════════════════════"
echo "✅ 构建完成！产物在 $OUT/"
ls -lh "$OUT"/ 2>/dev/null
echo "══════════════════════════════════════════════════════════════"
