#!/usr/bin/env bash
# Build the Rust jks-core binary and install it to herdr-plugin/jks/bin/jks-core.
# Pass --install to also copy it to ${JKS_HOME:-~/.local/share/jks}/bin/jks-core.
# Pass --if-stale to skip cargo build when bin/jks-core is already newer than rust/ sources.
set -euo pipefail
install_home=0
if_stale=0
target_dir="${CARGO_TARGET_DIR:-}"
extra=()
while [ $# -gt 0 ]; do
  case $1 in
    --install) install_home=1 ;;
    --if-stale) if_stale=1 ;;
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
dst="$here/bin/jks-core"

is_stale() {
  [ -x "$dst" ] || return 0
  local f
  for f in "$manifest" "$repo/rust/Cargo.lock" "$repo/rust/build.rs"; do
    if [ -f "$f" ] && [ "$f" -nt "$dst" ]; then return 0; fi
  done
  if [ -d "$repo/rust/src" ]; then
    while IFS= read -r f; do
      if [ -n "$f" ] && [ "$f" -nt "$dst" ]; then return 0; fi
    done < <(find "$repo/rust/src" -type f -name '*.rs')
  fi
  return 1
}

rebuilt=0
if [ "$if_stale" = 0 ] || is_stale; then
  if ! command -v cargo >/dev/null 2>&1; then
    if [ "$if_stale" = 1 ] && [ -x "$dst" ]; then
      echo "build.sh: warning: $dst may be older than rust/ sources, but cargo is not installed; keeping existing binary" >&2
    else
      echo "build.sh: cargo is not installed (install Rust via https://rustup.rs)" >&2
      exit 2
    fi
  else
    cargo build --release --manifest-path "$manifest" ${extra[@]+"${extra[@]}"}
    effective_target="${target_dir:-$repo/rust/target}"
    src="$effective_target/release/jks-core"
    [ -f "$src" ] || { echo "build.sh: expected binary at $src" >&2; exit 1; }
    mkdir -p "$(dirname "$dst")"
    tmp="$dst.tmp.$$"
    cp "$src" "$tmp"
    chmod 755 "$tmp"
    mv -f "$tmp" "$dst"
    echo "built $dst"
    rebuilt=1
  fi
fi

installed=0
if [ "$install_home" = 1 ] && [ -x "$dst" ]; then
  hbin="${JKS_HOME:-$HOME/.local/share/jks}/bin"
  hdst="$hbin/jks-core"
  if [ "$rebuilt" = 1 ] || [ ! -x "$hdst" ] || ! cmp -s "$dst" "$hdst"; then
    mkdir -p "$hbin"
    htmp="$hdst.tmp.$$"
    cp "$dst" "$htmp"
    chmod 755 "$htmp"
    mv -f "$htmp" "$hdst"
    echo "installed $hdst"
    installed=1
  fi
fi

if { [ "$rebuilt" = 1 ] || [ "$installed" = 1 ]; } && [ -S "${JKS_HOME:-$HOME/.local/share/jks}/jksd.sock" ]; then
  echo "note: jksd is running; restart with 'jks daemon stop && jks daemon start' to pick up the new binary"
fi
