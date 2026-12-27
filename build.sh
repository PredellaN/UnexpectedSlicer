#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

MAIN_REF="${MAIN_REF:-main}"
BUILTIN_REF="${BUILTIN_REF:-builtin-libslic3r}"
BUILTIN_SO="$SCRIPT_DIR/native/bin/linux-x64/libunexpectedslicer_slic3r.so"

BLENDER_BIN="${BLENDER_BIN:-}"
if [ -z "$BLENDER_BIN" ]; then
    candidates=()
    if command -v blender &>/dev/null; then
        candidates+=("$(command -v blender)")
    fi
    candidates+=("$HOME/Applications"/blender-*/blender /usr/bin/blender /usr/local/bin/blender)
    for candidate in "${candidates[@]}"; do
        if [ -x "$candidate" ] && "$candidate" --version &>/dev/null; then
            BLENDER_BIN="$candidate"
            break
        fi
    done
fi

if [ -z "$BLENDER_BIN" ]; then
    echo "Error: blender executable not found" >&2
    exit 1
fi

mkdir -p "$SCRIPT_DIR/release"

TMPROOT="$(mktemp -d)"
cleanup() { rm -rf "$TMPROOT"; }
trap cleanup EXIT

# 1. Build standard split-platform release from main
MAIN_DIR="$TMPROOT/main"
mkdir -p "$MAIN_DIR"
git archive "$MAIN_REF" | tar -xf - -C "$MAIN_DIR"
rm -f "$MAIN_DIR/.gitignore" "$MAIN_DIR/build.sh"

echo "==> Building $MAIN_REF release zips..."
(
    cd "$MAIN_DIR"
    "$BLENDER_BIN" \
        --command extension build --split-platforms \
        --output-filepath "$SCRIPT_DIR/release/UnexpectedSlicer.zip"
)

# 2. Build Linux x64 release with bundled libslic3r from builtin-libslic3r
if [ ! -f "$BUILTIN_SO" ]; then
    echo "Error: bundled libslic3r not found at $BUILTIN_SO" >&2
    echo "Build it first with scripts/build_libslic3r.sh or the builder-ubuntu-24.04 Docker image." >&2
    exit 1
fi

BUILTIN_DIR="$TMPROOT/builtin"
mkdir -p "$BUILTIN_DIR"
git archive "$BUILTIN_REF" | tar -xf - -C "$BUILTIN_DIR"
rm -f "$BUILTIN_DIR/.gitignore" "$BUILTIN_DIR/build.sh"
mkdir -p "$BUILTIN_DIR/native/bin/linux-x64"
cp "$BUILTIN_SO" "$BUILTIN_DIR/native/bin/linux-x64/libunexpectedslicer_slic3r.so"

# Restrict manifest platforms to linux-x64 in the staging copy only
python3 - "$BUILTIN_DIR/blender_manifest.toml" <<'PY'
import re, sys
from pathlib import Path
p = Path(sys.argv[1])
text = p.read_text()
text = re.sub(
    r'platforms\s*=\s*\[.*?\]',
    'platforms = [\n    "linux-x64"\n]',
    text,
    flags=re.S,
)
p.write_text(text)
PY

echo "==> Building $BUILTIN_REF (linux-x64) release zip..."
(
    cd "$BUILTIN_DIR"
    "$BLENDER_BIN" \
        --command extension build --split-platforms \
        --output-filepath "$SCRIPT_DIR/release/UnexpectedSlicer-builtin.zip"
)

echo "==> Release artifacts:"
ls -lh "$SCRIPT_DIR/release/"UnexpectedSlicer*.zip
