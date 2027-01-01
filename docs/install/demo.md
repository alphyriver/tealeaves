# Try the demo

The demo runs the web app on invented data, so you can look around before setting anything up. It is one file, needs only
Docker with Compose, and downloads about 500 MB: no graphics card, no model server and no chats of your own. It has
containers and a database of its own, so it can't touch a real install.

## Start it

```bash
curl -fsSLO https://github.com/kissahq/tealeaves/releases/latest/download/docker-compose.demo.yml
docker compose -f docker-compose.demo.yml up -d
```

The command ends once the demo's data is loaded. Then `docker compose -f docker-compose.demo.yml ps` should list
`demo-postgres` and `demo` as running. Run the commands below in the same folder.

## Sign in

Open <http://127.0.0.1:8080> and sign in as `admin`, with the password `tealeaves-demo`. The demo answers only on the machine
it runs on. If something else already uses port 8080, such as an install of your own, start the demo on another and open
that one:

```bash
TEALEAVES_DEMO_PORT=8090 docker compose -f docker-compose.demo.yml up -d
```

## What you can see

Three people are tracked, with summaries, topics, follow-ups, the models' readings of each person, life events, the
reviewing model's checks and analysis runs. You can search their messages too; what you type isn't kept. Everyone in the demo is invented.

Only the web app and its database run. No worker, model or importer does, so nothing new is imported or analysed. Every
page says so, what can't work is switched off with the reason beside it, and the backups, jobs and models you see are
marked as examples. **Overview** starts with a short route through the demo.

To run tealeaves on your own chats, [choose a setup](setups.md).

## Stop it

```bash
docker compose -f docker-compose.demo.yml down
```

The demo's database is kept, with what you changed in it, and `up -d` starts it again. If you chose another
port, put `TEALEAVES_DEMO_PORT=` and that port in front of the command again.

## Remove it

```bash
docker compose -f docker-compose.demo.yml down -v
```

This also deletes the demo's database and keys. Then you can delete the file.
