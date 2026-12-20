#!/bin/sh
set -eu
umask 077

uid=${PUID:-1000}
gid=${PGID:-10}
case "$uid" in ''|*[!0-9]*) echo "PUID muss numerisch sein." >&2; exit 1 ;; esac
case "$gid" in ''|*[!0-9]*) echo "PGID muss numerisch sein." >&2; exit 1 ;; esac
if [ "$uid" -eq 0 ]; then
    echo "PUID muss größer als 0 sein." >&2
    exit 1
fi

if [ "$(id -u)" -eq 0 ]; then
    for dir in "${STATE_DIR:-/xyz/state}" "${MODEL_DIR:-/xyz/models}" "${TLS_DIR:-/app/zertifikat}"; do
        mkdir -p -- "$dir"
        chown -- "$uid:$gid" "$dir"
    done
    exec gosu "$uid:$gid" "$@"
fi
exec "$@"
