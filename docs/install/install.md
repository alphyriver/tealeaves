<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../logo/tealeaves-dark.svg">
  <img src="../logo/tealeaves-light.svg" alt="tealeaves" height="48">
</picture>

# Installing with Docker Compose

Four steps to a running app, from the released images. Check the [requirements](requirements.md) first. To look around on
invented data before that, run the [demo](https://github.com/kissahq/tealeaves/blob/main/README.md#try-it-with-demo-data).

1. **Make a folder and download two files** of the [latest release](https://github.com/kissahq/tealeaves/releases/latest):

    ```bash
    mkdir tealeaves && cd tealeaves
    curl -fsSLo docker-compose.yml https://github.com/kissahq/tealeaves/releases/latest/download/compose.yaml
    curl -fsSLo .env https://github.com/kissahq/tealeaves/releases/latest/download/example.env
    ```

    You should see both with `ls -A`: `.env` and `docker-compose.yml`.

2. **Set two things in `.env`.** `ADMIN_PASSWORD` is the password you will sign in with, at least 12 characters. `TZ` and
    `TEALEAVES__TIMEZONE` are your time zone, such as `America/New_York`: remove the `#` in front of both. Every other line
    can stay as it is. `docker compose config --quiet` should print nothing. Later, **Settings > Schedules** shows the time
    zone and when each part runs next.

3. **Start it:**

    ```bash
    docker compose --profile ollama up -d
    ```

    The first start downloads the images. `docker compose ps` should then list every service as `Up`. Without an NVIDIA
    graphics card, first set the two lines in [local models](local-models.md#without-an-nvidia-gpu), and leave out
    `--profile ollama`.

4. **Sign in.** Open <http://127.0.0.1:8080> and sign in as `admin` with your `ADMIN_PASSWORD`. You should see the Overview,
    saying that nothing has been read yet.

**Next:** download the [language models](local-models.md#the-bundled-ollama), then the [first steps](first-steps.md) import your
chats.

## If you need it

- [Use a model server you already have](local-models.md#your-own-model-server) instead of the bundled Ollama
- [Open it from other devices](../guides/reverse-proxy.md), behind an HTTPS reverse proxy: it listens on this machine only
- [Sign in with your own provider](../guides/signing-in.md#single-sign-on)
- [Chart the numbers in Grafana](../guides/dashboards.md)
- [Keep profile pictures in S3](../reference/privacy.md#profile-pictures)
- [Keep the install in git](settings.md#keeping-the-install-in-git) and deploy it with a tool
- [Every setting and key](settings.md)

If a step shows something else, see [troubleshooting](../guides/troubleshooting.md).
