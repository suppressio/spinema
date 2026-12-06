#!/bin/sh
set -e
mkdir -p /srv/spinema
share="${SHARE:-samba}"
# samba/both still need the smbd in the image; dlna-only needs neither it nor FUSE
case "$share" in samba|both)
    # SMB_ACCESS=password: the Samba user spinema with SMB_PASSWORD (set on every start)
    case "${SMB_ACCESS:-guest}" in
        guest) spinema-share guest ;;
        password)
            [ -n "$SMB_PASSWORD" ] || { echo "SMB_ACCESS=password needs SMB_PASSWORD" >&2; exit 1; }
            printf '%s\n' "$SMB_PASSWORD" | spinema-share password
            unset SMB_PASSWORD ;;
        *) echo "SMB_ACCESS must be guest or password (got: $SMB_ACCESS)" >&2; exit 1 ;;
    esac
    smbd --foreground --no-process-group & ;;
esac
set -- --mount /srv/spinema/Disks --encoder "${ENCODER:-auto}" --share "$share"
[ -n "$HTTP_PORT" ] && set -- "$@" --http-port "$HTTP_PORT"
[ -n "$AUDIO_LANG" ] && set -- "$@" --audio-lang "$AUDIO_LANG"
[ -n "$AUDIO_FILES" ] && set -- "$@" --audio-files "$AUDIO_FILES"
[ "$LIGHT" = "off" ] && set -- "$@" --no-light
[ "$HEAVY" = "on" ] && set -- "$@" --heavy
[ -n "$SUBS" ] && set -- "$@" --subs "$SUBS"
[ -n "$SUB_DEPTH" ] && set -- "$@" --sub-depth "$SUB_DEPTH"
[ -n "$LOADER" ] && set -- "$@" --loader "$LOADER"
[ "$LOOKUP" = "on" ] && set -- "$@" --lookup
# exec: bd3d_fs.py receives docker stop's SIGTERM (via tini) and unmounts cleanly
# DRIVE: a Blu-ray drive passed to the container (the movie appears when a disc is in)
exec python3 /app/bd3d_fs.py "$@" /films ${DRIVE:+"$DRIVE"}
