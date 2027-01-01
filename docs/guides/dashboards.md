# Dashboards

How to see the numbers over time in Grafana. There are six dashboards, and they are optional: the web app shows everything it needs without
them. They read two places: VictoriaMetrics, which holds the figures over time, and views in Postgres with counts, dates,
labels and people's names. Neither holds any text from your chats
([what the role can read](../reference/what-is-kept.md#what-the-dashboards-can-read)).

People appear by name, so decide who can open Grafana.

Days are in your time zone (`timezone`), as on the app's pages. The dashboards read it from the database, so there is nothing
to set in Grafana. The time axis of a chart is in your browser's time zone.

## With everything in the stack

Nothing is sent until an address is set, and Status says so. For the stack's own VictoriaMetrics, set this in `.env`:

```bash
TEALEAVES__METRICS__VICTORIAMETRICS_URL=http://victoriametrics:8428
```

An install built from source, with `docker-compose.build.yml`, then starts a VictoriaMetrics and a Grafana of its own with
`COMPOSE_PROFILES=obs` in `.env`. Open <http://127.0.0.1:3000> and sign in as `admin` with the password that
`docker compose exec grafana cat /run/secrets/tealeaves/grafana_admin_password` prints.

With the released images, `COMPOSE_PROFILES=obs` starts only VictoriaMetrics, because the dashboards are files in the repository.
Use a Grafana of your own with it, as below.

## Your own VictoriaMetrics

Set its address in `.env`, or `metrics.victoriametrics_url` in `config.yaml`:

```bash
TEALEAVES__METRICS__VICTORIAMETRICS_URL=http://192.168.1.10:8428
```

- The dashboards go back years, so it needs a long retention, for example `-retentionPeriod=100y`. Metrics older than the
    retention are dropped on import.
- An install that sent figures with 0.12.0 or earlier and set no address goes on using the stack's own. To
    stop it, set the address to nothing: `TEALEAVES__METRICS__VICTORIAMETRICS_URL=`.
- The worker sends the figures again only when they change, and all of them when it starts with a new address. After
    emptying a VictoriaMetrics, or with `metrics.push_after_import` off, send them all once with `docker compose exec worker python -m tealeaves push-metrics`.
- Forgetting someone, deleting a chat or merging people deletes the figures of the people who are gone at every address that
    figures of theirs were ever sent to, also after you change the address or take it out. When one doesn't answer, the page
    says so once and names the series that are left. For 30 days, tealeaves tries again whenever it counts figures. tealeaves keeps no name or password of an earlier address, so one that asks for them is left to you. To delete
    the series there yourself, with the series and the address from the message, and `-u name:password` if it asks:

    ```sh
    curl http://192.168.1.10:8428/api/v1/admin/tsdb/delete_series \
      --data-urlencode 'match[]={job=~"tealeaves_.*",person="p017"}'
    ```

## Your own Grafana

The files are in [`app/grafana` on GitHub](https://github.com/kissahq/tealeaves/tree/main/app/grafana) in the repository.

1. Install the Business Charts plugin: `grafana cli plugins install volkovlabs-echarts-panel`, or
    `GF_INSTALL_PLUGINS=volkovlabs-echarts-panel` on the container. It draws the radar and calendar panels; everything
    else is built in.
2. Copy `provisioning/datasources/tealeaves.yaml` and `provisioning/dashboards/tealeaves.yaml` into Grafana's
    provisioning folders, and `dashboards/*.json` into the folder the second file names
    (`/var/lib/grafana/dashboards/tealeaves`). Copy the dashboards again after an update of tealeaves, for what changed
    in them.
3. Give Grafana these environment variables:
    - `TEALEAVES_VM_URL`: your VictoriaMetrics address.
    - `TEALEAVES_PG_HOST`: `127.0.0.1:5433` if Grafana runs on the same host. If it runs in a container or on another
        machine, set `POSTGRES_BIND` in `.env` to an address it can reach and use that. With `app/docker-compose.yml`, change
        the address in the postgres service's `ports` instead.
4. Give it the password of the role it signs in with, `grafana_ro`. Mount the file at
    `/run/secrets/tealeaves/grafana_db_password`, or replace the `$__file{...}` line with the password itself.
    - With `docker-compose.yml`: `docker compose exec api cat /run/secrets/tealeaves/grafana_db_password` prints it.
    - With `app/docker-compose.yml`: it is `secrets/grafana_db_password`.

**Next:** [the metrics reference](../reference/metrics-reference.md) says what each figure means and how far to trust it.
