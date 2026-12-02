#!/usr/bin/env bash
# kdna work — 一键开发环境配置
# 用法: bash scripts/setup_dev.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "╔══════════════════════════════════════════╗"
echo "║        kdna work — 环境配置              ║"
echo "╚══════════════════════════════════════════╝"
echo ""

# ─── 1. Python 3.11+（tomllib 的真实下限；基线 3.12，上限 <3.14 防依赖兼容风险）──
echo "▶ [1/5] 检查 Python..."
PYTHON=""
for candidate in python3.12 python3.13 python3.11 python3; do
  if command -v "$candidate" &>/dev/null; then
    ver=$("$candidate" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
    major="${ver%%.*}"
    minor="${ver#*.}"
    # config.py imports tomllib (3.11+ stdlib) — a 3.10 venv passes a 3.10
    # floor but cannot run e2e. Cap below 3.14: 3.12 is the tested baseline
    # (ROADMAP/CI) and bleeding-edge majors risk dependency incompatibility.
    if [ "$major" -eq 3 ] && [ "$minor" -ge 11 ] && [ "$minor" -le 13 ]; then
      # Functional smoke: version match is not enough — a broken interpreter
      # build (e.g. a bottle linked against a newer system libexpat) passes
      # the version check but dies at import time. Probe the exact stdlib
      # modules the project needs before trusting the candidate.
      if "$candidate" -c "import tomllib, pyexpat" &>/dev/null; then
        PYTHON="$candidate"
        break
      fi
    fi
  fi
done

if [ -z "$PYTHON" ]; then
  echo "  ✗ 未找到 Python 3.11–3.13（tomllib 需要 3.11+，基线 3.12）。请安装："
  echo "    macOS:  brew install python@3.12"
  echo "    Ubuntu: sudo apt install python3.12 python3.12-venv"
  echo "    通用:   https://www.python.org/downloads/"
  exit 1
fi
echo "  ✓ 使用 $($PYTHON --version) ($PYTHON)"

# ─── 2. 创建 venv + 安装后端依赖 ────────────────────────────────────────────────
echo ""
echo "▶ [2/5] 创建 Python 虚拟环境..."
VENV="$ROOT/.venv"
NEED_CREATE=0
if [ ! -d "$VENV" ]; then
  NEED_CREATE=1
else
  # Check the venv's Python version — recreate if outside the supported 3.11–3.13 window
  # (e.g. created by system 3.9/3.10, which cannot import tomllib, or a too-new 3.14).
  VENV_VER=$("$VENV/bin/python3" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || echo "0.0")
  VENV_MINOR="${VENV_VER#*.}"
  if [ "${VENV_VER%%.*}" -ne 3 ] || [ "$VENV_MINOR" -lt 11 ] || [ "$VENV_MINOR" -gt 13 ]; then
    echo "  ⚠ 已有 venv 使用 Python ${VENV_VER}（需要 3.11–3.13），重建..."
    rm -rf "$VENV"
    NEED_CREATE=1
  fi
fi
if [ "$NEED_CREATE" -eq 1 ]; then
  "$PYTHON" -m venv "$VENV"
  echo "  ✓ 已创建 $VENV ($($VENV/bin/python3 --version))"
else
  echo "  ✓ 已存在 $VENV ($($VENV/bin/python3 --version))"
fi

echo "  安装后端依赖（pip install -e '.[dev,messaging,bedrock]'）..."
"$VENV/bin/pip" install --quiet --upgrade pip setuptools wheel
"$VENV/bin/pip" install --quiet -e "$ROOT/kdna-work[dev,messaging,bedrock]"
echo "  ✓ 后端依赖安装完成（含 messaging/bedrock extras — 全量 pytest 需要）"

echo "  安装 KDNA Python Core（vendor/kdna-python-sdk）..."
# [argon2] 让受密码保护的 .kdna 资产可被 in-process 加载（verify_authorized_load、
# GUI 授权加载路径都需要；缺了它 KDNA_KDF_UNSUPPORTED，B0 授权链路假红）。
"$VENV/bin/pip" install --quiet -e "$ROOT/vendor/kdna-python-sdk[argon2]"
echo "  ✓ KDNA Python Core 0.6.0 安装完成（in-process 容器解析，无需 Node）"

# ─── 3. Node.js ────────────────────────────────────────────────────────────────
echo ""
echo "▶ [3/5] 检查 Node.js..."
if command -v node &>/dev/null; then
  NODE_VER=$(node --version)
  echo "  ✓ Node $NODE_VER"
else
  echo "  ⚠ 未找到 Node.js。GUI 构建需要 Node 20+："
  echo "    macOS:  brew install node"
  echo "    通用:   https://nodejs.org/"
  echo "  （跳过后端不受影响，GUI 构建稍后手动执行）"
fi

# ─── 4. 前端依赖 ───────────────────────────────────────────────────────────────
echo ""
echo "▶ [4/5] 安装前端依赖..."
if command -v npm &>/dev/null; then
  cd "$ROOT/kdna-work/surfaces/gui"
  npm install --silent
  echo "  ✓ 前端依赖安装完成"
  cd "$ROOT"
else
  echo "  ⚠ npm 不可用，跳过前端依赖安装"
fi

# ─── 5. KDNA CLI（可选，Python Core 已覆盖核心操作）─────────────────────────────
echo ""
echo "▶ [5/5] 检查 KDNA CLI（可选）..."

# Minimum supported kdna CLI version. Keep in sync with
# kdna-work/packaging/native-runtime/package.json and
# e2e-workspace/verify_toolchain.py (MIN_CLI_VERSION).
MIN_CLI_VERSION="0.46.0"

# Compare two dotted versions: returns 0 if $1 >= $2.
version_gte() {
  [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]
}

if command -v kdna &>/dev/null; then
  CLI_VER_RAW=$(kdna --version 2>&1 | head -n1)
  CLI_VER=$(echo "$CLI_VER_RAW" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)
  if [ -z "$CLI_VER" ]; then
    echo "  ⚠ kdna CLI 已安装但无法解析版本（'$CLI_VER_RAW'）。"
    echo "    建议升级到 ≥ $MIN_CLI_VERSION: npm install -g @aikdna/kdna-cli@latest"
  elif version_gte "$CLI_VER" "$MIN_CLI_VERSION"; then
    echo "  ✓ kdna CLI ${CLI_VER}（≥ ${MIN_CLI_VERSION}，studio/unpack 等扩展操作可用）"
  else
    echo "  ✗ kdna CLI ${CLI_VER} 低于最低支持版本 ${MIN_CLI_VERSION}。"
    echo "    旧版 CLI 打出的资产是 JSON payload，Python Core（期望 CBOR）无法解码。"
    echo "    升级: npm install -g @aikdna/kdna-cli@latest"
  fi
elif command -v npx &>/dev/null; then
  echo "  ⚠ kdna 未全局安装。核心操作（inspect/validate/plan-load/load/pack）"
  echo "    已由 Python Core 进程内处理，无需 Node。"
  echo "    studio 创作和 unpack 需要 CLI: npm install -g @aikdna/kdna-cli @aikdna/kdna-studio-cli"
else
  echo "  ⚠ kdna CLI 和 npx 均不可用。核心操作不受影响（Python Core）。"
  echo "    studio 创作和 unpack 需要: npm install -g @aikdna/kdna-cli @aikdna/kdna-studio-cli"
fi

# ─── 完成 ──────────────────────────────────────────────────────────────────────
echo ""
echo "════════════════════════════════════════════"
echo "✅ 环境配置完成！"
echo ""
echo "启动后端:"
echo "  $VENV/bin/kdna-work-server --cwd ~/your-project --port 8765"
echo ""
echo "启动 GUI（需要 Node + Rust）:"
echo "  cd kdna-work/surfaces/gui && npm run tauri dev"
echo ""
echo "运行测试:"
echo "  make test"
echo "════════════════════════════════════════════"
