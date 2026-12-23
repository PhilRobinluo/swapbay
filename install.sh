#!/usr/bin/env bash
set -euo pipefail

BIN_DIR="${SWAPBAY_BIN_DIR:-$HOME/.local/bin}"
LINK_PATH="$BIN_DIR/swapbay"
SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_BIN="$SCRIPT_DIR/bin/swapbay"
UNINSTALL=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [--bin-dir DIR] [--uninstall]

Installs the `swapbay` CLI symlink (Python 3.10+ stdlib only, zero pip deps).
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --bin-dir)
      shift
      [ $# -gt 0 ] || { echo "Error: --bin-dir requires a path" >&2; exit 1; }
      BIN_DIR="$1"
      LINK_PATH="$BIN_DIR/swapbay"
      ;;
    --uninstall)
      UNINSTALL=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -L "$LINK_PATH" ] || [ -f "$LINK_PATH" ]; then
    rm -f "$LINK_PATH"
    echo "Removed $LINK_PATH"
  else
    echo "Nothing to remove at $LINK_PATH"
  fi
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required (3.10+)." >&2
  exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"Error: Python 3.10+ required, found {sys.version.split()[0]}")
print(f"Python check OK: {sys.version.split()[0]}")
PY

if [ ! -f "$REPO_BIN" ]; then
  echo "Error: expected launcher at $REPO_BIN" >&2
  exit 1
fi

chmod +x "$REPO_BIN"
mkdir -p "$BIN_DIR"
ln -sf "$REPO_BIN" "$LINK_PATH"

echo "Installed: $LINK_PATH -> $REPO_BIN"
case ":${PATH}:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Note: add $BIN_DIR to your PATH (e.g. export PATH=\"$BIN_DIR:\$PATH\")." ;;
esac
echo ""
echo "30-second quickstart:"
echo "  swapbay demo           # Try the interactive 128 GB switchboard (no models needed)"
echo "  swapbay scan           # Read-only scan of Apple Silicon RAM, engines & weights"
echo "  swapbay scan --write   # Generate ~/.config/swapbay/config.json"
echo "  swapbay up             # Start SwapBay on http://127.0.0.1:4375"
