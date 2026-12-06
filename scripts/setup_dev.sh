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
NODE_READY=0
if command -v node &>/dev/null; then
  NODE_VER=$(node --version)
  if [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 22 ] && command -v npm &>/dev/null; then
    NODE_READY=1
    echo "  ✓ Node $NODE_VER"
  fi
fi
if [ "$NODE_READY" -eq 0 ]; then
  echo "  ⚠ 图形界面与原生 KDNA 运行时需要 Node.js 22 或更新版本以及 npm。"
  echo "    安装后重新运行 make setup：https://nodejs.org/"
fi

# ─── 4. 前端依赖 ───────────────────────────────────────────────────────────────
echo ""
echo "▶ [4/5] 安装前端依赖..."
if [ "$NODE_READY" -eq 1 ]; then
  npm --prefix "$ROOT/kdna-work/surfaces/gui" ci --silent
  echo "  ✓ 前端依赖安装完成"
else
  echo "  已跳过前端依赖安装"
fi

# ─── 5. 使用仓库锁定的本地 KDNA CLI ─────────────────────────────────────────────
echo ""
echo "▶ [5/5] 安装本地 KDNA CLI..."

# Keep the release pin in sync with
# kdna-work/packaging/native-runtime/package.json,
# kdna-work/coworker/tools/kdna_native.py, and
# e2e-workspace/verify_toolchain.py (MIN_CLI_VERSION).
MIN_CLI_VERSION="0.47.4"
if [ "$NODE_READY" -eq 1 ]; then
  NATIVE="$ROOT/kdna-work/packaging/native-runtime"
  npm --prefix "$NATIVE" ci --silent
  CLI_JS="$NATIVE/node_modules/@aikdna/kdna-cli/src/cli.js"
  CLI_VER=$(node "$CLI_JS" --version)
  if [ "$CLI_VER" != "$MIN_CLI_VERSION" ]; then
    echo "  ✗ 本地 KDNA CLI 与仓库发行坐标不一致，预期 $MIN_CLI_VERSION。" >&2
    exit 1
  fi
  echo "  ✓ 已安装本地 KDNA CLI $CLI_VER"
else
  echo "  已跳过原生 KDNA CLI 安装"
fi

# ─── 完成 ──────────────────────────────────────────────────────────────────────
echo ""
echo "════════════════════════════════════════════"
echo "✅ 环境配置完成！"
echo ""
echo "启动后端:"
if [ "$NODE_READY" -eq 1 ]; then
  printf '  export COWORKER_KDNA_CLI_JS="%s"\n' "$CLI_JS"
fi
echo "  $VENV/bin/kdna-work-server --cwd ~/your-project --port 8765"
echo ""
echo "启动 GUI（需要 Node + Rust）:"
echo "  cd kdna-work/surfaces/gui && npm run tauri dev"
echo ""
echo "运行测试:"
echo "  make test"
echo "════════════════════════════════════════════"
