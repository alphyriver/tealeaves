# The tealeaves Postgres image: Postgres 19 with pgvector. It starts like the image it is built on, except that it
# stops when it finds Postgres 16 data, which it can't read (entrypoint.sh, docs/install/postgres.md). The backup
# service runs it with tealeaves-backup.sh (docs/guides/backups.md). CI, the screenshots and the demo use the
# same pgvector version (tests/test_postgres_image.py).
FROM pgvector/pgvector:1.0.0-pg19
# Copies of the files at the top of the repository (tests/test_licence_in_images.py).
COPY LICENSE THIRD_PARTY.md /usr/share/licenses/tealeaves/
COPY entrypoint.sh /usr/local/bin/tealeaves-postgres-entrypoint.sh
# The backup service (#4) runs this image too, for a pg_dump that matches the server, and encrypts with age.
# apt-get upgrade takes Debian's security fixes released since the base image was built (the image scan, #159, fails on
# a HIGH or CRITICAL finding that has a fix).
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends age \
 && rm -rf /var/lib/apt/lists/*
# Group 10001 may read the password file (docker/docker-compose.yml). A container's group_add doesn't outlive the step from
# root to postgres, which takes its groups from this image, so postgres is in the group here too (#501).
RUN groupadd -g 10001 tealeaves && usermod -aG tealeaves postgres
COPY backup.sh /usr/local/bin/tealeaves-backup.sh
# The roles the database grants to, which a one-database dump doesn't carry (#276): made on the first start with an
# empty data folder, and kept at a fixed path to run before restoring into a server made any other way.
COPY roles.sql /usr/local/share/tealeaves/roles.sql
COPY roles.sql /docker-entrypoint-initdb.d/00-tealeaves-roles.sql
ENTRYPOINT ["tealeaves-postgres-entrypoint.sh"]
# Fewer writes for one person's analysis database on an SSD (#105): full-page images were most of the WAL bytes,
# so they're compressed, and a checkpoint every 15 minutes rather than 5 makes fewer of them (a crash takes a
# little longer to recover). Checkpoints aren't logged each time; Postgres still warns when they come too often.
# 256 MB of shared buffers instead of the default 128 MB (#161): during an import the background writer flushed
# about as much as the checkpoints did, evicting pages that were dirtied again soon after; a page kept in memory
# until the next checkpoint is written once.
CMD ["postgres", "-c", "wal_compression=zstd", "-c", "checkpoint_timeout=15min", "-c", "log_checkpoints=off", \
     "-c", "shared_buffers=256MB"]
