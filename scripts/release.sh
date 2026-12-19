#!/usr/bin/env bash
# 打包发布：构建前端 → 打 wheel（内置预构建 dist）→ 用 gh 创建 GitHub Release。
#
# 产物是 basic_memory_platform-<版本>-py3-none-any.whl，一个文件就是一个完整的
# 平台版本；Release 正文里的 `sha256: <hex>` 行是平台后台升级时的第二校验来源
# （对应 backend/basic_memory_platform/infrastructure/runtime/releases.py）。
#
# 用法：
#   bash scripts/release.sh            # 版本号取自 pyproject.toml 的 version
#   bash scripts/release.sh v0.2.0     # 显式指定 tag（须与 pyproject.toml 一致）
#
# 前置：已安装 gh 并 gh auth login；工作区干净（避免把半成品发出去）。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# ---- 版本号：唯一来源是 pyproject.toml ----
APP_VERSION="$(python -c "import tomllib,pathlib;print(tomllib.loads(pathlib.Path('pyproject.toml').read_text('utf-8'))['project']['version'])")"
if [ -z "$APP_VERSION" ]; then
  echo "✗ 读不到 version（pyproject.toml）" >&2
  exit 1
fi
TAG="${1:-v${APP_VERSION#v}}"
if [ "${TAG#v}" != "${APP_VERSION#v}" ]; then
  echo "✗ tag $TAG 与 pyproject.toml 版本 $APP_VERSION 不一致：先改版本号再发版" >&2
  exit 1
fi

# ---- 工作区必须干净（已提交的内容才构成一个版本）----
if [ -n "$(git status --porcelain)" ]; then
  echo "✗ 工作区不干净：先提交再发版" >&2
  git status --short >&2
  exit 1
fi
if ! git rev-parse "$TAG" >/dev/null 2>&1; then
  echo "→ 本地没有 tag $TAG，在 HEAD 上创建"
  git tag "$TAG"
fi

echo "→ 发布 $TAG（对应版本 $APP_VERSION）"

# ---- 构建前端（wheel 会把 dist 打进包）----
echo "→ 构建前端"
(
  cd frontend
  [ -d node_modules ] || pnpm install --frozen-lockfile
  pnpm build
)

# ---- 打 wheel ----
echo "→ 构建 wheel"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
rm -rf build dist
python -m pip wheel --no-deps --wheel-dir "$STAGE" .
WHEEL="$(ls "$STAGE"/basic_memory_platform-"$APP_VERSION"-*.whl 2>/dev/null | head -1)"
if [ -z "$WHEEL" ]; then
  echo "✗ 没有构建出 basic_memory_platform-$APP_VERSION-*.whl" >&2
  exit 1
fi
ASSET="$(basename "$WHEEL")"
SHA256="$(sha256sum "$WHEEL" | cut -d' ' -f1)"
echo "→ 产物：$ASSET"
echo "→ sha256: $SHA256"

# ---- 创建 Release（正文里的 sha256 行是升级器的校验来源）----
echo "→ 创建 GitHub Release $TAG"
NOTES="$(mktemp)"
{
  echo "平台 $APP_VERSION"
  echo ""
  echo "sha256: $SHA256"
  echo ""
  echo "升级方式：管理后台 → 平台升级 → 检查更新 → 升级。"
} > "$NOTES"

if gh release view "$TAG" >/dev/null 2>&1; then
  echo "→ Release $TAG 已存在，追加 / 覆盖产物"
  gh release upload "$TAG" "$STAGE/$ASSET" --clobber
  gh release edit "$TAG" --notes-file "$NOTES"
elif git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null 2>&1; then
  echo "→ 远端已有 tag $TAG，直接挂到该 tag 上"
  gh release create "$TAG" "$STAGE/$ASSET" \
    --title "$APP_VERSION" \
    --notes-file "$NOTES" \
    --verify-tag
else
  gh release create "$TAG" "$STAGE/$ASSET" \
    --title "$APP_VERSION" \
    --notes-file "$NOTES" \
    --target "$(git rev-parse --abbrev-ref HEAD)"
fi

echo "✓ 发布完成：$TAG"
echo "  部署端在「系统管理后台 → 平台升级」即可看到并一键更新。"
