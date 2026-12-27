# Postgres with pgBackRest, for the main database, its second copy and the backups.
FROM postgres:18-trixie@sha256:6ffe8a1f493d046f17c6ba72238347d9b9c63bf90d1dd385ecee394942eaf8bc
RUN apt-get update \
    && apt-get install -y --no-install-recommends pgbackrest curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY postgresql.conf pg_hba.conf /etc/postgresql/
COPY accounts.sql /docker-entrypoint-initdb.d/
COPY start.sh backup.sh /usr/local/bin/
ENTRYPOINT ["start.sh"]
CMD ["postgres"]
