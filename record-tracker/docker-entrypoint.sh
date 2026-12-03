#!/bin/sh
set -e

# /data is a directory mounted from the host and may belong to whoever made it there.
# Give it to the tracker user (uid 1001) once, then run as that user.
if [ "$(id -u)" = "0" ]; then
  if [ "$(stat -c %u /data 2>/dev/null)" != "1001" ]; then
    chown -R tracker:tracker /data 2>/dev/null || true
  fi
  exec setpriv --reuid=tracker --regid=tracker --clear-groups "$@"
fi

exec "$@"
