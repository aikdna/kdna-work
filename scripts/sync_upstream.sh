#!/usr/bin/env bash
# kdna work — OpenWorker 上游同步脚本
#
# 策略：subtree merge（非 rebase）
#   - 上游代码作为 kdna-work/ 子目录存在
#   - 同步时拉取上游最新 → 合并到 kdna-work/ → 手动解决冲突
#   - 我们的 kdna 改动几乎全是新增文件，冲突概率极低
#
# 用法：
#   bash scripts/sync_upstream.sh              # 拉取并合并最新 main
#   bash scripts/sync_upstream.sh v0.2.0       # 合并指定 tag/branch
#   bash scripts/sync_upstream.sh --dry-run    # 只 fetch，不合并

set -euo pipefail
cd "$(dirname "$0")/.."

UPSTREAM_REPO="https://github.com/andrewyng/openworker.git"
UPSTREAM_REMOTE="openworker-upstream"
SUBTREE_PREFIX="kdna-work"
TARGET="${1:-main}"
# --dry-run 是开关而非分支名；若被当作 $1 传入，目标分支回退到 main
if [ "$TARGET" = "--dry-run" ]; then
    TARGET="main"
fi

echo "╔══════════════════════════════════════════════════╗"
echo "║  kdna work — OpenWorker 上游同步                ║"
echo "╚══════════════════════════════════════════════════╝"
echo ""

# 1. 确保 upstream remote 存在
if ! git remote | grep -q "^${UPSTREAM_REMOTE}$"; then
    echo "▶ 添加 upstream remote: ${UPSTREAM_REPO}"
    git remote add "$UPSTREAM_REMOTE" "$UPSTREAM_REPO"
else
    echo "✓ upstream remote 已存在"
fi

# 2. Fetch
echo "▶ Fetching ${UPSTREAM_REMOTE}/${TARGET}..."
git fetch "$UPSTREAM_REMOTE" "$TARGET" --tags

FETCH_HEAD=$(git rev-parse "${UPSTREAM_REMOTE}/${TARGET}")
echo "  上游 HEAD: ${FETCH_HEAD:0:12}"

# 3. 显示上游新增 commit
echo ""
echo "▶ 上游新增 commit（自上次同步）："
LAST_SYNC=$(git log --oneline --grep="sync: upstream" -1 --format="%H" 2>/dev/null || echo "")
# 首次同步：回落到 UPSTREAM.md/台账里 pin 的基线（70e4610a3 起），不是"无基线"
if [ -z "$LAST_SYNC" ] && [ -f scripts/upstream-divergence.json ]; then
    LAST_SYNC=$(python3 -c "import json; print(json.load(open('scripts/upstream-divergence.json'))['baseline'])" 2>/dev/null || echo "")
    [ -n "$LAST_SYNC" ] && echo "  (基线来自 pinned upstream-divergence.json: ${LAST_SYNC:0:12})"
fi
if [ -n "$LAST_SYNC" ]; then
    git log --oneline "${LAST_SYNC}..${UPSTREAM_REMOTE}/${TARGET}" -- 2>/dev/null | head -20 || echo "  (无法比较)"
else
    echo "  (首次同步，无基线)"
fi

if [ "${1:-}" = "--dry-run" ]; then
    echo ""
    echo "✓ Dry-run 完成。使用 'bash scripts/sync_upstream.sh' 执行实际合并。"
    exit 0
fi

# 4. 确认
echo ""
read -p "▶ 确认合并 ${UPSTREAM_REMOTE}/${TARGET} → ${SUBTREE_PREFIX}/ ? [y/N] " confirm
if [[ "$confirm" != "y" && "$confirm" != "Y" ]]; then
    echo "已取消。"
    exit 0
fi

# 5. Subtree merge
echo ""
echo "▶ 执行 subtree merge..."
echo "  策略: 上游新文件直接引入，冲突文件手动解决"
echo ""

# 使用 git subtree merge（如果 kdna-work/ 已有内容）
# 首次需要 git subtree add，后续用 git subtree pull
if git log --oneline --all --grep="subtree" | grep -q "kdna-work"; then
    git subtree pull --prefix="$SUBTREE_PREFIX" "$UPSTREAM_REMOTE" "$TARGET" \
        --squash -m "sync: upstream openworker ${TARGET} (${FETCH_HEAD:0:8})"
else
    # 首次：我们的 kdna-work/ 不是通过 subtree add 引入的
    # 使用 read-tree + merge 方式
    echo "  首次同步：使用 read-tree 方式合并..."
    
    # 创建临时分支
    git checkout -b sync-upstream-temp
    
    # 读取上游树到 kdna-work/ 前缀
    git remote add tmp-upstream "$UPSTREAM_REPO" 2>/dev/null || true
    git fetch tmp-upstream "$TARGET"
    
    # 合并（允许不相关历史）
    git merge tmp-upstream/"$TARGET" --allow-unrelated-histories \
        -m "sync: upstream openworker ${TARGET} (${FETCH_HEAD:0:8})" \
        --no-edit || {
        echo ""
        echo "⚠ 合并有冲突。请手动解决后运行："
        echo "    git add -A && git commit"
        echo ""
        echo "  冲突大概率只出现在以下文件（我们的追加式修改）："
        echo "    - kdna-work/surfaces/gui/src/api.ts (末尾追加)"
        echo "    - kdna-work/surfaces/gui/src/components/Sidebar.test.tsx (props)"
        echo "    - kdna-work/surfaces/gui/src/App.tsx (KdnaPanel 路由)"
        echo ""
        echo "  解决后运行: bash scripts/sync_upstream.sh --finish"
        exit 1
    }
    
    git remote remove tmp-upstream 2>/dev/null || true
    git checkout main
    git merge sync-upstream-temp --no-edit
    git branch -d sync-upstream-temp
fi

echo ""
echo "✓ 同步完成！"
echo ""
echo "▶ 后续步骤："
echo "  1. make lint          # 确认语法无误"
echo "  2. make test          # 运行 kdna 测试"
echo "  3. cd kdna-work/surfaces/gui && npx tsc --noEmit  # 前端类型检查"
echo "  4. 检查上游 CHANGELOG 是否有破坏性变更"
echo ""
