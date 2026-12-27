# Postgres with pgBackRest, for the main database, its second copy and the backups.
FROM postgres:19-trixie@sha256:a3b48114862b375a73475637947e96ac529f8833eb805f85e9b3c7257e5f03e8
RUN apt-get update \
    && apt-get install -y --no-install-recommends pgbackrest curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY postgresql.conf pg_hba.conf /etc/postgresql/
COPY accounts.sql /docker-entrypoint-initdb.d/
COPY start.sh backup.sh /usr/local/bin/
ENTRYPOINT ["start.sh"]
CMD ["postgres"]
