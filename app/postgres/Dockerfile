# The tealeaves Postgres image: Postgres 19 with pgvector, plus the Postgres 16 server files that pg_upgrade needs
# to move data made before 0.6.1. On its first start with an empty data folder and Postgres 16 data mounted at
# /var/lib/postgresql-16, it upgrades that data by itself (entrypoint.sh); otherwise it starts like the image it
# is built on. docs/upgrading-postgres.md.
FROM pgvector/pgvector:0.8.7-pg16 AS pg16

FROM pgvector/pgvector:0.8.7-pg19
# Both images are Debian 12 with the same libraries, so the Postgres 16 files run here as they are; pgvector is
# 0.8.7 in both, as pg_upgrade needs.
COPY --from=pg16 /usr/lib/postgresql/16 /usr/lib/postgresql/16
COPY --from=pg16 /usr/share/postgresql/16 /usr/share/postgresql/16
COPY entrypoint.sh /usr/local/bin/tealeaves-postgres-entrypoint.sh
ENTRYPOINT ["tealeaves-postgres-entrypoint.sh"]
CMD ["postgres"]
