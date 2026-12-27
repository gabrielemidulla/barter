#!/bin/sh
# Creates every secret that does not exist yet, in the folder `secrets` beside this file.
# Copy the finished folder to the second machine. It must hold the same secrets.
set -eu
umask 077
cd "$(dirname "$0")"
mkdir -p secrets/services

for name in database_owner_password database_api_password database_copier_password grafana_password; do
    [ -e "secrets/$name" ] || openssl rand -hex 32 >"secrets/$name"
done
if [ ! -e secrets/database_key ]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 3650 \
        -subj "/CN=transactor database" \
        -keyout secrets/database_key -out secrets/database_certificate 2>/dev/null
fi
if [ ! -e secrets/receipt_key ]; then
    docker run --rm --network none --user "$(id -u):$(id -g)" \
        --volume "$PWD/secrets:/secrets" "${TRANSACTOR_IMAGE:?}" create-key /secrets/receipt_key
fi
if [ ! -e secrets/pgbackrest ]; then
    sed "s/^repo1-cipher-pass=.*/repo1-cipher-pass=$(openssl rand -hex 32)/" \
        pgbackrest.example.conf >secrets/pgbackrest
    echo "Now say in secrets/pgbackrest where backups go."
fi
if [ ! -e secrets/alertmanager ]; then
    cp monitoring/alertmanager.example.yaml secrets/alertmanager
    echo "Now say in secrets/alertmanager who gets alerts."
fi
# Containers read them as users of their own. The folder itself is closed to everyone else.
chmod 700 secrets
chmod 755 secrets/services
find secrets -type f -exec chmod 444 {} +
