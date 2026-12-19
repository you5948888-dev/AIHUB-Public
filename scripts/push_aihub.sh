#!/bin/bash
# 把 AIHUB 推送到新的私有仓库
#
# 用法：
#   bash scripts/push_aihub.sh <仓库地址> [分支]
#
# 默认推送 main 分支（**含完整演进历史**，便于回溯）。
# 将来要公开时，用 clean-main 分支新建第二个仓库——它是干净历史，
# 不含 docs/ 与 knowledge_base/ 的任何记录。
#
# 例：
#   bash scripts/push_aihub.sh https://github.com/you5948888-dev/AIHub.git
#   bash scripts/push_aihub.sh <公开仓库地址> clean-main

set -e

REPO_URL="$1"
BRANCH="${2:-main}"
REMOTE_NAME="aihub"

if [ -z "$REPO_URL" ]; then
    echo "用法: bash scripts/push_aihub.sh <仓库地址> [分支]"
    echo ""
    echo "先在 https://github.com/new 创建**私有**仓库："
    echo "  Repository name : AIHub"
    echo "  Visibility      : Private"
    echo "  Initialize      : 全部不勾选"
    echo ""
    echo "分支说明："
    echo "  main        完整历史，适合私有仓库 —— 默认"
    echo "  clean-main  干净历史，适合将来公开时新建仓库"
    exit 1
fi

cd "$(dirname "$0")/.."

if ! git rev-parse --verify "$BRANCH" >/dev/null 2>&1; then
    echo "!! 分支不存在: $BRANCH"
    exit 1
fi

echo "==> 待推送分支: $BRANCH"
COMMITS=$(git rev-list --count "$BRANCH")
echo "    提交数: $COMMITS"

# 检查**最新版本**里有没有内部资料
WORKTREE_DOCS=$(git ls-tree -r --name-only "$BRANCH" | grep -c "^docs/" || true)
WORKTREE_KB=$(git ls-tree -r --name-only "$BRANCH" | grep -c "^knowledge_base/" || true)
echo "    最新版本中的 docs/: $WORKTREE_DOCS"
echo "    最新版本中的 knowledge_base/: $WORKTREE_KB"

if [ "$WORKTREE_DOCS" != "0" ] || [ "$WORKTREE_KB" != "0" ]; then
    echo ""
    echo "!! 最新版本里仍包含内部资料，已中止。请检查 .gitignore。"
    exit 1
fi

if [ "$BRANCH" = "main" ]; then
    echo ""
    echo "    注意：main 的**历史提交**里含有 docs。"
    echo "    推到私有仓库没问题；**将来公开务必用 clean-main 新建仓库**，"
    echo "    不要把这个私有仓库直接转公开。"
fi

echo ""
echo "==> 配置远端 $REMOTE_NAME"
if git remote | grep -qx "$REMOTE_NAME"; then
    git remote set-url "$REMOTE_NAME" "$REPO_URL"
else
    git remote add "$REMOTE_NAME" "$REPO_URL"
fi
git remote -v | grep "^$REMOTE_NAME" || true

echo "==> 推送 $BRANCH → $REPO_URL 的 main 分支"
git push "$REMOTE_NAME" "$BRANCH:main"

echo ""
echo "完成。仓库地址：$REPO_URL"
echo ""
echo "提醒：本地 main / clean-main 两个分支都保留，日常开发照常用 main。"
echo "     将来公开：bash scripts/push_aihub.sh <新仓库地址> clean-main"
