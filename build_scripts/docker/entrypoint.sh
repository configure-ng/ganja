#!/bin/sh
# Starts Ganja as the user PUID and group PGID, not as root, so that what it
# writes to the mounted folders belongs to whoever owns them outside.
set -e

if [ "$(id -u)" = 0 ] && [ "$PUID" != 0 ]; then
    # The ganja group may upgrade yt-dlp.
    as_user="setpriv --reuid=$PUID --regid=$PGID --groups=$PGID,$(id -g ganja)"
    for folder in /app/ganja-songs /home/ganja/.ganja; do
        # Docker creates a missing folder for root alone.
        $as_user test -w "$folder" || chown "$PUID:$PGID" "$folder"
    done
    exec $as_user "$0" "$@"
fi

exec ganja -d /app/ganja-songs/ --headless "$@"
