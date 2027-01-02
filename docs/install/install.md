<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../logo/tealeaves-dark.svg">
  <img src="../logo/tealeaves-light.svg" alt="tealeaves" height="48">
</picture>

# Installing with Docker Compose

Four steps to a running app, from the released images. Check the [requirements](requirements.md) and
[choose a setup](setups.md) first: counts only, search without a graphics card, a model server you have, or the bundled Ollama. To look around on invented
data before that, run the [demo](demo.md).

1. **Make a folder and download two files** of the [latest release on GitHub](https://github.com/kissahq/tealeaves/releases/latest):

    ```bash
    mkdir tealeaves && cd tealeaves
    curl -fsSLo docker-compose.yml https://github.com/kissahq/tealeaves/releases/latest/download/compose.yaml
    curl -fsSLo .env https://github.com/kissahq/tealeaves/releases/latest/download/example.env
    ```

    You should see both with `ls -A`: `.env` and `docker-compose.yml`. These steps are for release 0.13.0 and later.

2. **Set two things in `.env`.** `ADMIN_PASSWORD` is the password you will sign in with, at least 12 characters. `TZ` and
    `TEALEAVES__TIMEZONE` are your time zone, such as `America/New_York`: remove the `#` in front of both. If you chose a
    setup with a model, add [its lines](setups.md). Every other line can stay as it is. `docker compose config --quiet`
    should print nothing. Later, **Settings > Schedules** shows the time zone and when each part runs next.

3. **Start it:**

    ```bash
    docker compose up -d
    ```

    The first start downloads the images. `docker compose ps` should then list [seven services](../index.md#step-3-start-tealeaves)
    as `Up`, and one more with the bundled Ollama. `keys` isn't among them: it makes the keys and ends. No graphics card is needed.

4. **Sign in.** Open <http://127.0.0.1:8080> and sign in as `admin` with your `ADMIN_PASSWORD`. You should see the Overview,
    saying that nothing has been read yet.

**Next:** the [first steps](first-steps.md) import your chats. Everything that is counted works from here. Your
[setup](setups.md) says how you know that the rest is ready too.

## If you need it

- [Add a language model later](setups.md), or a graphics card
- [Open it from other devices](../guides/reverse-proxy.md), behind an HTTPS reverse proxy: it listens on this machine only
- [Sign in with your own provider](../guides/signing-in.md#single-sign-on)
- [Chart the numbers in Grafana](../guides/dashboards.md)
- [Keep profile pictures in S3](../guides/pictures-in-s3.md)
- [Keep the install in git](settings.md#keeping-the-install-in-git) and deploy it with a tool
- [Change a setting](settings.md), or [a key or password](keys.md)

If a step shows something else, see [troubleshooting](../guides/troubleshooting.md).
