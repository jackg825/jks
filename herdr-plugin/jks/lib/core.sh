# Shared lookup for the compiled Rust jks-core binary.
jks_core_bin() {
  if [ -n "${JKS_CORE_BIN:-}" ] && [ -x "$JKS_CORE_BIN" ]; then
    printf '%s' "$JKS_CORE_BIN"; return 0
  fi
  local root=${JKS_PLUGIN_ROOT:-}
  if [ -z "$root" ]; then
    root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
  fi
  local cand
  for cand in \
    "$root/bin/jks-core" \
    "$root/../../rust/target/release/jks-core" \
    "$root/../../rust/target/debug/jks-core" \
    "${JKS_HOME:-$HOME/.local/share/jks}/bin/jks-core"
  do
    if [ -x "$cand" ]; then
      printf '%s' "$cand"; return 0
    fi
  done
  if cand=$(command -v jks-core 2>/dev/null) && [ -x "$cand" ]; then
    printf '%s' "$cand"; return 0
  fi
  echo "jks: missing jks-core binary; build it with: bash $root/build.sh" >&2
  return 2
}
st() {
  local b
  b=$(jks_core_bin) || return $?
  "$b" state "$@"
}
