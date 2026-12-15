#!/usr/bin/env bash
# Build a one-file xj-scan executable for Linux or macOS.
#
# Usage:
#   cd <repo-root>
#   pip install pyinstaller
#   bash packaging/build.sh
#
# Output: dist/xj-scan  (Linux) or dist/xj-scan  (macOS, single executable)
#
# The macOS build produces a plain executable, not a .app bundle.  To build
# a .app bundle add --windowed to the pyinstaller call; for distribution you
# would also need to codesign it to bypass Gatekeeper.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

echo "=== xj-scanner build (Linux/macOS) ==="
echo "Python: $(python3 --version)"
echo "PyInstaller: $(python3 -m PyInstaller --version 2>/dev/null || echo 'not installed')"

# Ensure pyinstaller is available (skip if already present to avoid externally-managed-environment errors)
if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
    python3 -m pip install --quiet pyinstaller
fi

# Clean previous build artefacts
rm -rf build/ dist/

# Run PyInstaller
python3 -m PyInstaller \
    --clean \
    --noconfirm \
    packaging/xj-scan.spec

echo ""
echo "=== Smoke test ==="
./dist/xj-scan --version
./dist/xj-scan --cli DEMO --seconds 3
echo ""
echo "--- TRX smoke test ---"
./dist/xj-scan --vehicle trx --cli DEMO --seconds 3

echo ""
echo "Build complete: dist/xj-scan"
