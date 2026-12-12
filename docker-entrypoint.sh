#!/bin/sh
set -e

DB_FILE="${DB_PATH:-/data/xmr_eta.db}"
DATA_DIR=$(dirname "$DB_FILE")
TARGET_UID="${PUID:-1000}"
TARGET_GID="${PGID:-1000}"

can_write_as() {
    _uid="$1"
    _gid="$2"
    setpriv --reuid="$_uid" --regid="$_gid" --clear-groups sh -c '
        dir="$1"
        db="$2"
        touch "$dir/.xmr_eta_write_test" && rm -f "$dir/.xmr_eta_write_test" || exit 1
        for f in "$db" "${db}-wal" "${db}-shm"; do
            if [ -e "$f" ] && [ ! -w "$f" ]; then
                exit 1
            fi
        done
    ' _ "$DATA_DIR" "$DB_FILE" 2>/dev/null
}

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR"
    DIR_UID=$(stat -c '%u' "$DATA_DIR" 2>/dev/null || echo 0)
    DIR_GID=$(stat -c '%g' "$DATA_DIR" 2>/dev/null || echo 0)

    # 1. Explicit PUID/PGID
    if [ -n "${PUID:-}" ] || [ -n "${PGID:-}" ]; then
        chown -Rh "${TARGET_UID}:${TARGET_GID}" "$DATA_DIR" 2>/dev/null || true
        if can_write_as "$TARGET_UID" "$TARGET_GID"; then
            echo "[entrypoint] Running as configured PUID:PGID (${TARGET_UID}:${TARGET_GID})"
            export HOME=/home/xmr
            exec setpriv --reuid="$TARGET_UID" --regid="$TARGET_GID" --clear-groups "$@"
        fi
    fi

    # 2. Default non-root user xmr (1000:1000)
    if can_write_as 1000 1000; then
        echo "[entrypoint] Running as xmr (1000:1000)"
        export HOME=/home/xmr
        exec setpriv --reuid=1000 --regid=1000 --init-groups "$@"
    fi

    # 3. Existing non-root host directory owner (for host bind mounts with ACLs)
    if [ "$DIR_UID" != "0" ] && can_write_as "$DIR_UID" "$DIR_GID"; then
        echo "[entrypoint] Running as host directory owner (${DIR_UID}:${DIR_GID}) for bind-mount compatibility"
        export HOME=/home/xmr
        exec setpriv --reuid="$DIR_UID" --regid="$DIR_GID" --clear-groups "$@"
    fi

    # 4. Try aligning ownership to xmr (1000:1000) and re-test writeability
    chown -Rh 1000:1000 "$DATA_DIR" 2>/dev/null || true
    if can_write_as 1000 1000; then
        echo "[entrypoint] Fixed $DATA_DIR ownership; running as xmr (1000:1000)"
        export HOME=/home/xmr
        exec setpriv --reuid=1000 --regid=1000 --init-groups "$@"
    fi

    # 5. Refuse to silently run public web service as root unless explicitly opted in
    if [ "${ALLOW_ROOT_FALLBACK:-0}" = "1" ]; then
        echo "[entrypoint] WARNING: Non-root write test failed on $DATA_DIR (owner=${DIR_UID}:${DIR_GID}). ALLOW_ROOT_FALLBACK=1 set; falling back to $(id -u):$(id -g)."
    else
        echo "[entrypoint] ERROR: Non-root write test failed on $DATA_DIR (owner=${DIR_UID}:${DIR_GID}). Refusing to run as root. Fix directory permissions or set PUID/PGID (or ALLOW_ROOT_FALLBACK=1 if unavoidable with host ACLs)." >&2
        exit 1
    fi
fi

exec "$@"
