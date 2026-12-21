#!/bin/bash
# Starts Priorset in its container.
#
# By default the image runs its own Postgres next to the server, keeping its files in /data (mount a volume
# there). That Postgres has no network port: it listens on a socket only this container's user can open, so
# nothing outside the container can reach it and it needs no password.
#
# Set DATABASE_URL to a Postgres of your own and only the server starts.
set -uo pipefail

BUNDLED="postgresql://ps@/ps?host=/run/priorset"
if [ "${DATABASE_URL:-}" != "$BUNDLED" ]; then
    exec "$@"
fi

PGDATA=/data/postgres
SOCKET=/run/priorset
log() { printf 'priorset: %s\n' "$*" >&2; }

if [ ! -w /data ]; then
    log "can't write to /data, where your notes are kept. Start Priorset with a Docker volume: -v priorset:/data"
    exit 1
fi

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    log "first start: setting up the database in /data"
    initdb --pgdata="$PGDATA" --username=ps --auth=trust --encoding=UTF8 --locale=C.UTF-8 >/dev/null || exit 1
fi
made_by=$(cat "$PGDATA/PG_VERSION")
if [ "$made_by" != "$PG_MAJOR" ]; then
    log "your notes were saved by Postgres $made_by, and this image runs Postgres $PG_MAJOR. Run the Priorset image you had before."
    exit 1
fi

postgres -D "$PGDATA" -c listen_addresses='' -c unix_socket_directories="$SOCKET" -c unix_socket_permissions=0700 &
pg=$!
tries=0
until pg_isready -q -h "$SOCKET" -U ps -d postgres; do
    if ! kill -0 "$pg" 2>/dev/null || [ "$tries" -ge 120 ]; then
        log "the database didn't start; see the messages above"
        exit 1
    fi
    tries=$((tries + 1))
    sleep 0.5
done
if [ -z "$(psql -h "$SOCKET" -U ps -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'ps'")" ]; then
    createdb -h "$SOCKET" -U ps ps || exit 1
fi

"$@" &
app=$!

# docker stop sends TERM: stop the server first, then the database, cleanly.
trap 'kill -TERM "$app" 2>/dev/null' TERM INT
unset finished
until [ -n "${finished:-}" ]; do  # a signal interrupts the wait without a process finishing: wait again
    wait -n -p finished "$app" "$pg"
    status=$?
done

if [ "$finished" = "$pg" ]; then
    log "the database stopped unexpectedly (exit code $status)"
    kill -TERM "$app" 2>/dev/null
    wait "$app"
    exit 1
fi
kill -INT "$pg" 2>/dev/null  # Postgres' fast shutdown: closes connections and writes everything out
wait "$pg"
exit "$status"
