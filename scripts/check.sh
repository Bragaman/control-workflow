#!/bin/sh
# Run the same source, release and contract checks locally and on CI.
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"

# Cleanup tests need a complete /proc view. A host user may also own protected
# services (for example systemd) whose cwd/fds cannot be inspected. CI already
# enters this script as PID 1; local Linux runs use the same isolation, without sudo.
if [ "$(uname -s)" = Linux ] && [ "$$" -ne 1 ]; then
    exec unshare --user --map-current-user --pid --fork --mount-proc --kill-child \
        setpriv --no-new-privs sh "$PWD/scripts/check.sh" "$@"
fi

cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
python3 -m ruff check
cargo test --locked
cargo build --locked --release
python3 scripts/release_audit.py
CONTROL_WORKFLOW_BIN="${CARGO_TARGET_DIR:-$PWD/target}/release/control-workflow" PYTHONDONTWRITEBYTECODE=1 \
    python3 -m unittest discover -s tests -v
