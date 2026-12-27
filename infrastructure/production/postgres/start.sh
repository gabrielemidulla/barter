#!/bin/sh
# start.sh postgres      the main database, or the second copy if COPY_OF names the main one
# start.sh restore ...   put the newest backup in place of the data; options go to pgBackRest
set -eu

# Postgres wants the key to be its own.
install -d -o postgres -g postgres -m 700 /run/postgres-tls
install -o postgres -g postgres -m 600 /run/secrets/database_key /run/postgres-tls/server.key
install -o postgres -g postgres -m 644 /run/secrets/database_certificate /run/postgres-tls/server.crt
install -d -o postgres -g postgres -m 700 "$(dirname "$PGDATA")" "$PGDATA"

case "$1" in
restore)
    shift
    exec gosu postgres pgbackrest --stanza=main --delta "$@" restore
    ;;
postgres)
    if [ -n "${COPY_OF:-}" ] && [ ! -s "$PGDATA/PG_VERSION" ]; then
        echo "Copying the main database at $COPY_OF"
        address="host=$COPY_OF port=${COPY_OF_PORT:-5432} user=copier application_name=copy"
        address="$address sslmode=verify-ca sslrootcert=/run/postgres-tls/server.crt"
        PGPASSWORD=$(cat /run/secrets/database_copier_password) gosu postgres \
            pg_basebackup --dbname="$address" --pgdata="$PGDATA" \
            --write-recovery-conf --wal-method=stream --checkpoint=fast
    fi
    exec docker-entrypoint.sh postgres -c config_file=/etc/postgresql/postgresql.conf
    ;;
*)
    exec "$@"
    ;;
esac
