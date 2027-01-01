# Signing in

How to sign in with the built-in admin or with your own sign-in provider, and how to get back in when nobody can. You can keep
both ways. Every page needs a sign-in: only the sign-in page, the static files and the health check are open.

## The built-in admin

The account `admin` signs in with `ADMIN_PASSWORD` from `.env`, which needs at least 12 characters. To change it, change the line
and run `docker compose up -d`. A shorter one isn't used: the one from before still works, and `docker compose logs keys` says so.

- If the line is empty, a password is made on the first start. This prints the one in use:

    ```bash
    docker compose exec api cat /run/secrets/tealeaves/admin_password
    ```

- Changing it doesn't sign anyone out. To do that too, use Sign out on other devices under Settings, Account, Sign-in.
- Nobody types a password into a setup page, and none is stored in the database.

## Single sign-on

Any OpenID Connect provider works.

1. In the provider, make a client for tealeaves: confidential or public, with the scopes `openid profile email` and the
    redirect URI that Settings, Account, Sign-in shows.
2. In Settings, Account, Sign-in, fill in the issuer URL, the client ID, the client secret (empty for a public client),
    and the group or user that may sign in. Save, then press Test sign-in.
3. Sign in through the provider. A new account waits until an admin lets it in: sign in as `admin`, open Settings,
    Account, Sign-in, and choose Make admin, Make user or Turn away. A user reads every page but the admin ones and changes
    nothing but how many rows their own lists show and their own recent searches.
4. If you like, turn the built-in admin off on the same page. That is allowed only while a single sign-on account is an
    admin, so you can't lock yourself out.

The client secret is stored encrypted with `session.key`. If `OIDC_CLIENT_SECRET` is set in `.env`, that one
is used instead. The sign-in uses the authorization code flow with PKCE, and checks the ID token's signature, issuer, audience,
expiry and nonce. A public client needs a provider that signs with a key pair (RS256 or ES256), because HS256 tokens are
checked with the secret.

### Set up in the deploy config

Single sign-on can also be set in `.env` (or as `auth.oidc` in `config.yaml`; the environment wins). The page then shows
it and can't change it.

| Setting | What it is |
| --- | --- |
| `TEALEAVES_OIDC_ISSUER` | The provider's issuer URL. Setting it turns single sign-on on |
| `TEALEAVES_OIDC_CLIENT_ID` | The client ID |
| `OIDC_CLIENT_SECRET` | The client secret, if the provider gives one |
| `TEALEAVES_OIDC_CLIENT_SECRET_FILE` | A file with the client secret, instead of the line above |
| `TEALEAVES_OIDC_ADMIN_GROUPS` | Groups whose members are admins, with commas between them |
| `TEALEAVES_OIDC_USER_GROUPS` | Groups whose members are users, who read and change nothing but how many rows their lists show and their recent searches |
| `TEALEAVES_OIDC_GROUPS_CLAIM` | The claim in the ID token that lists the groups (`groups`) |
| `TEALEAVES_OIDC_PROVIDER_NAME` | The name on the sign-in button (default: Sign in with SSO) |

With admin or user groups set, the groups decide access at every sign-in and nobody waits: admin, user, or turned away.
Removing someone from a group takes effect at their next sign-in.

## If no admin can sign in

From the server:

```bash
docker compose exec api python -m tealeaves auth accounts          # every account and its access
docker compose exec api python -m tealeaves auth make-admin NAME   # let an account in (a username or id)
docker compose exec api python -m tealeaves auth turn-away NAME
docker compose exec api python -m tealeaves auth admin on          # bring the built-in admin back
```

## How long a sign-in lasts

- A session ends after 7 days without use (`auth.session_days`), and never lasts longer than 30 days
    (`auth.session_max_days`), so the provider checks the account and its groups again.
- Turning single sign-on off ends its sessions. A page left open after its session ends stops refreshing and says so, with
    a link back to it after signing in.
- Signing out ends the session in tealeaves only. The provider's own session stays, so single sign-on comes straight back
    in.
- Connected apps keep their own tokens and don't sign in.

## Limits on wrong tries

Five wrong passwords for a username, or twenty from one address, make sign-in wait until the oldest of them is 15 minutes
old. Behind a proxy, set `API_TRUSTED_PROXIES` ([reverse proxy](reverse-proxy.md)), or every client counts as one address.

The Telegram login has a limit of its own in 15 minutes: three phone numbers, since each makes Telegram send a code, and
eight codes or two-step passwords. The MCP server lets one address present 20 wrong or missing tokens in 15 minutes.

What else guards the pages is in the [threat model](../reference/threat-model.md#the-web-app-port-8080).

**Next:** [put tealeaves behind a reverse proxy](reverse-proxy.md) to open it from other devices.
