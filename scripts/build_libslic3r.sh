#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PRUSASLICER_TAG="${PRUSASLICER_TAG:-version_2.9.8}"
DEPS_DIR="$ROOT_DIR/deps"
PRUSASLICER_SRC="${PRUSASLICER_SRC:-$DEPS_DIR/PrusaSlicer}"
DEPS_BUILD_DIR="$DEPS_DIR/build-deps"
DEPS_INSTALL_DIR="$DEPS_DIR/install"
NATIVE_BUILD_DIR="$DEPS_DIR/build-bridge"

# Detect Blender platform tag
UNAME_S="$(uname -s)"
UNAME_M="$(uname -m)"
case "${UNAME_S}-${UNAME_M}" in
    Linux-x86_64)   PLATFORM="linux-x64" ; LIB_NAME="libunexpectedslicer_slic3r.so" ;;
    Darwin-arm64)   PLATFORM="macos-arm64" ; LIB_NAME="libunexpectedslicer_slic3r.dylib" ;;
    MINGW*|MSYS*|CYGWIN*) PLATFORM="windows-x64" ; LIB_NAME="unexpectedslicer_slic3r.dll" ;;
    *) echo "Unsupported platform: ${UNAME_S}-${UNAME_M}" >&2; exit 1 ;;
esac

OUT_DIR="$ROOT_DIR/native/bin/$PLATFORM"

if [ ! -d "$PRUSASLICER_SRC/.git" ]; then
    echo "==> Cloning PrusaSlicer ($PRUSASLICER_TAG)..."
    mkdir -p "$DEPS_DIR"
    git clone --depth 1 --branch "$PRUSASLICER_TAG" https://github.com/prusa3d/PrusaSlicer.git "$PRUSASLICER_SRC"
fi

echo "==> Configuring PrusaSlicer core dependencies..."
PLATFORM_PKGS="ZLIB"
if [ "$UNAME_S" = "Darwin" ]; then
    PLATFORM_PKGS="ZLIB;CURL"
fi

cmake -S "$PRUSASLICER_SRC/deps" -B "$DEPS_BUILD_DIR" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
    -DPrusaSlicer_deps_DEP_INSTALL_PREFIX="$DEPS_INSTALL_DIR" \
    -DPrusaSlicer_deps_PACKAGE_EXCLUDES="wxWidgets|OCCT|OpenCSG|Catch2|OpenSSL" \
    -DPrusaSlicer_deps_PLATFORM_PACKAGES="$PLATFORM_PKGS"

echo "==> Building PrusaSlicer core dependencies..."
TOTAL_CPUS="$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)"
THREADS_PER_CORE="$(lscpu 2>/dev/null | awk -F: '/Thread\(s\) per core/ {gsub(/ /, "", $2); print $2}' || echo 1)"
THREADS_PER_CORE="${THREADS_PER_CORE:-1}"
JOBS=$((TOTAL_CPUS - THREADS_PER_CORE))
if [ "$JOBS" -lt 1 ]; then
    JOBS=1
fi
CMAKE_BUILD_PARALLEL_LEVEL="$JOBS" cmake --build "$DEPS_BUILD_DIR" -j 1

echo "==> Configuring unexpectedslicer_slic3r bridge..."
cmake -S "$ROOT_DIR/native" -B "$NATIVE_BUILD_DIR" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_PREFIX_PATH="$DEPS_INSTALL_DIR" \
    -DPRUSASLICER_SRC="$PRUSASLICER_SRC"

echo "==> Building unexpectedslicer_slic3r bridge (-j $JOBS)..."
cmake --build "$NATIVE_BUILD_DIR" --target unexpectedslicer_slic3r -j "$JOBS"

mkdir -p "$OUT_DIR"
cp "$NATIVE_BUILD_DIR/$LIB_NAME" "$OUT_DIR/$LIB_NAME.tmp"
mv -f "$OUT_DIR/$LIB_NAME.tmp" "$OUT_DIR/$LIB_NAME"
echo "==> Installed $OUT_DIR/$LIB_NAME"
