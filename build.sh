#!/bin/bash
# Build script for RefChecker package
# This script cleans previous builds and creates a fresh package

set -e  # Exit on any error

echo "🧹 Cleaning previous builds..."
rm -rf dist/ build/ src/*.egg-info/

# The wheel serves the web UI from backend/static. It is built here, from the
# current web-ui sources, and never committed: a committed bundle goes stale
# and the wheel would ship an old interface. Set SKIP_WEB=1 to package without
# rebuilding (only when backend/static was just built from these sources).
if [[ "${SKIP_WEB:-0}" != "1" ]]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "❌ npm is required to build the web UI (or set SKIP_WEB=1)." >&2
    exit 1
  fi
  echo "🖥️  Building the web UI..."
  (cd web-ui && npm ci --no-audit --no-fund && npm run build)
  rm -rf backend/static
  mkdir -p backend/static
  cp -R web-ui/dist/. backend/static/
fi
if [[ ! -f backend/static/index.html ]]; then
  echo "❌ backend/static/index.html is missing; the wheel would have no web UI." >&2
  exit 1
fi

echo "🔖 Embedding the build commit..."
python scripts/write_build_info.py

echo "📦 Building package..."
python -m build

echo "✅ Build complete! Files created:"
ls -la dist/

echo ""
echo "To upload to PyPI:"
echo "  twine upload dist/* --username __token__"
echo ""
echo "To upload to Test PyPI (for testing):"
echo "  twine upload --repository testpypi dist/* --username __token__"