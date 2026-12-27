# Try the demo

The demo runs the web app on invented data, so you can look around before setting anything up. It needs only Docker with
Compose, and Git to fetch the files: no GPU, no model server and no chats of your own. It has containers and a database
of its own, so it can't touch a real install.

## Start it

```bash
git clone https://github.com/kissahq/tealeaves.git
cd tealeaves/docker
docker compose -f docker-compose.demo.yml up -d --build
```

The first build downloads what the app needs and takes a few minutes. Then
`docker compose -f docker-compose.demo.yml ps` should list `demo-postgres` and `demo` as running. Run this and the
commands below in that `docker` folder.

## Sign in

Print the password:

```bash
docker compose -f docker-compose.demo.yml exec demo cat /data/secrets/admin_password
```

Then open <http://127.0.0.1:8080> and sign in as `admin`. The demo answers only on the machine it runs on. If something
else already uses port 8080, such as an install of your own, start the demo on another and open that one:

```bash
TEALEAVES_DEMO_PORT=8090 docker compose -f docker-compose.demo.yml up -d
```

## What you can see

Three people are tracked, with summaries, topics, follow-ups, the models' readings of each person, life events, the
reviewing model's checks and analysis runs. Everyone in the demo is invented.

Only the web app and its database run. No worker, model or importer does, so nothing new is imported or analysed, and a
question on Ask gets no answer. The Status page shows some steps as unfinished, and may say that the worker is busy with
one. Don't upload chats of your own: they would be kept, unread, until you remove the demo.

To run tealeaves on your own chats, follow [installing](install.md).

## Stop it

```bash
docker compose -f docker-compose.demo.yml down
```

The demo's database is kept, with what you changed in it, and `up -d` starts it again. If you chose another
port, put `TEALEAVES_DEMO_PORT=` and that port in front of the command again.

## Remove it

```bash
docker compose -f docker-compose.demo.yml down -v
docker image rm tealeaves-demo:local
```

The first deletes the demo's database and keys, and the second the image it built. Then you can delete the `tealeaves`
folder you cloned.
