#!/usr/bin/env bash
# Build the Rust jks-core binary and install it to herdr-plugin/jks/bin/jks-core.
# Pass --install to also copy it to ${JKS_HOME:-~/.local/share/jks}/bin/jks-core.
set -euo pipefail
install_home=0
target_dir="${CARGO_TARGET_DIR:-}"
extra=()
while [ $# -gt 0 ]; do
  case $1 in
    --install) install_home=1 ;;
    --target-dir)
      [ $# -ge 2 ] || { echo "build.sh: --target-dir requires a directory" >&2; exit 2; }
      target_dir=$2
      extra+=("$1" "$2")
      shift ;;
    --target-dir=*)
      target_dir=${1#--target-dir=}
      extra+=("$1") ;;
    *) extra+=("$1") ;;
  esac
  shift
done
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/../.." && pwd)
manifest="$repo/rust/Cargo.toml"
[ -f "$manifest" ] || { echo "build.sh: missing $manifest" >&2; exit 2; }
command -v cargo >/dev/null 2>&1 || { echo "build.sh: cargo is not installed (install Rust via https://rustup.rs)" >&2; exit 2; }
cargo build --release --manifest-path "$manifest" ${extra[@]+"${extra[@]}"}
effective_target="${target_dir:-$repo/rust/target}"
src="$effective_target/release/jks-core"
[ -f "$src" ] || { echo "build.sh: expected binary at $src" >&2; exit 1; }
dst="$here/bin/jks-core"
tmp="$dst.tmp.$$"
cp "$src" "$tmp"
chmod 755 "$tmp"
mv -f "$tmp" "$dst"
echo "built $dst"
if [ "$install_home" = 1 ]; then
  hbin="${JKS_HOME:-$HOME/.local/share/jks}/bin"
  mkdir -p "$hbin"
  htmp="$hbin/jks-core.tmp.$$"
  cp "$src" "$htmp"
  chmod 755 "$htmp"
  mv -f "$htmp" "$hbin/jks-core"
  echo "installed $hbin/jks-core"
fi
