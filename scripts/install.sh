#!/bin/sh
# Build the current checkout and delegate installation to its native installer.
set -eu
if [ "$#" -lt 2 ] || [ "$1" != "--prefix" ] || [ -z "$2" ]; then
    echo 'Usage: scripts/install.sh --prefix PATH [--bin-dir DIR | --no-path]' >&2
    exit 2
fi
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
command -v cargo >/dev/null 2>&1 || { echo 'cargo is required' >&2; exit 1; }
command -v rustc >/dev/null 2>&1 || { echo 'rustc is required' >&2; exit 1; }
host=$(cd "$root" && rustc -vV | sed -n 's/^host: //p')
[ -n "$host" ] || { echo 'Cannot determine Rust host target' >&2; exit 1; }
(cd "$root" && cargo build --locked --release --target "$host" --target-dir "$root/target")
exec "$root/target/$host/release/control-workflow" install "$@"
