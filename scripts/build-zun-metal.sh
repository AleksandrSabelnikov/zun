#!/bin/sh
# Use a standalone Apple toolchain for this build only, or fall back to Xcode.
set -eu
cd "$(dirname "$0")/.."
case "${1:---check}" in
    --check|--build|--prepare|--test-inkling) ;;
    *) echo "usage: sh scripts/build-zun-metal.sh [--prepare|--check|--build|--test-inkling]" >&2; exit 2 ;;
esac
toolchain=${ZUN_METAL_TOOLCHAIN:-"$HOME/.local/opt/zun-metal-27C47/Metal.xctoolchain"}
if [ -x "$toolchain/usr/bin/metal" ]; then
    export PATH="$toolchain/usr/bin:$PATH"
    export SDKROOT="$(xcrun --sdk macosx --show-sdk-path)"
elif [ -n "${ZUN_METAL_TOOLCHAIN:-}" ]; then
    echo "Missing compiler: $toolchain/usr/bin/metal" >&2
    exit 1
fi
if [ "${1:-}" = --prepare ]; then
    echo "Selected developer directory: ${DEVELOPER_DIR:-$(xcode-select -p)}"
    echo "Standalone: install Command Line Tools 27+ and set ZUN_METAL_TOOLCHAIN to the Metal.xctoolchain directory."
    echo "Default standalone location: $toolchain"
    echo "Alternative: install Xcode with a macOS 27+ SDK from https://developer.apple.com/xcode/"
    echo "Open Xcode once to finish setup. In Xcode > Settings > Components install Metal Toolchain."
    echo "Or, after Xcode setup, run the following manually from the project root:"
    echo 'export DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"'
    echo 'xcodebuild -downloadComponent MetalToolchain'
    echo 'sh scripts/build-zun-metal.sh --check'
    echo 'sh scripts/build-zun-metal.sh --build'
    exit 0
fi
sdk=$(xcrun --sdk macosx --show-sdk-version)
echo "macOS SDK $sdk"
if [ "${sdk%%.*}" -lt 27 ]; then
    echo "BLOCKED: macOS SDK 27+ required (Command Line Tools or Xcode)" >&2
    exit 1
fi
if ! xcrun --sdk macosx metal --version; then
    echo "BLOCKED: Metal Toolchain missing; see sh scripts/build-zun-metal.sh --prepare" >&2
    exit 1
fi
# Cargo compiles the actual kernels under the guard. Only build a separate
# probe for the standalone toolchain check.
if [ "${1:---check}" = --check ]; then
probe=$(mktemp -d "${TMPDIR:-/tmp}/zun-probe.XXXXXXXX")
trap 'rm -f "$probe/check.metallib" "$probe/check.metal"; rmdir "$probe"' EXIT
cat > "$probe/check.metal" <<'METAL'
#include <metal_stdlib>
kernel void zun_probe(device uint *out [[buffer(0)]], uint i [[thread_position_in_grid]]) { out[i] = i; }
METAL
python3 -I scripts/build_guard.py xcrun --sdk macosx metal -std=metal4.1 -mmacosx-version-min=27.0 -O2 "$probe/check.metal" -o "$probe/check.metallib"
test -s "$probe/check.metallib"
echo "Metal 4.1 compiler and linker OK"
fi
if [ "${1:---check}" = --build ] || [ "${1:---check}" = --test-inkling ]; then
    export RUSTUP_TOOLCHAIN="${RUSTUP_TOOLCHAIN:-nightly}"
    export RAYON_NUM_THREADS=1
    if [ "$1" = --test-inkling ]; then
        for filter in stacked_test:: stateful_causal_conv_test:: attention_token_logit_bias; do
            python3 -I scripts/build_guard.py nice -n 15 cargo test --offline --locked --release -j 1 \
                -p uzu-engine --features cpu,metal --target-dir target/zun-metal --lib -- "$filter" --test-threads=1
        done
    else
        out=target/zun-metal
        if [ "${ZUN_DISTRIBUTION:-0}" = 1 ]; then
            out=target/zun-metal-dist
            export RUSTFLAGS="${RUSTFLAGS:-} --remap-path-prefix=$HOME=/build --remap-path-prefix=$PWD=/src/zun"
            export CFLAGS="${CFLAGS:-} -ffile-prefix-map=$HOME=/build"
            export CXXFLAGS="${CXXFLAGS:-} -ffile-prefix-map=$HOME=/build"
        fi
        python3 -I scripts/build_guard.py --release-build cargo build --offline --locked --release -j 1 \
            -p cli --features metal --target-dir "$out"
    fi
fi
