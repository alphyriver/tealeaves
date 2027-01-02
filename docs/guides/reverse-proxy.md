# Behind a reverse proxy

The web app and the MCP server speak plain HTTP and listen on this machine only. To open them from other devices, put a
reverse proxy in front that serves them over HTTPS. This page has a working example for nginx, Caddy and Traefik, and
the settings tealeaves needs to know about the proxy. Settings here go in `.env`; run `docker compose up -d` after
changing them.

## What tealeaves needs

- **A host name of its own**, such as `tealeaves.example.com`. It doesn't work under a path like `example.com/tealeaves`,
    because its pages link to addresses that start at `/`.
- **Three headers from the proxy:**
    - `Host`, as the browser sent it. Without it, forms are refused with "this form was sent from another site".
    - `X-Forwarded-Proto`, so the sign-in cookie is kept to HTTPS and single sign-on returns to an `https://` address.
    - `X-Forwarded-For`, so wrong passwords count against the client's address and not the proxy's.
- **Room for large uploads.** A full Telegram export can be hundreds of megabytes. Raise the proxy's limit on the size of
    a request, and its timeout if it has one for a whole request. An export can also skip the proxy:
    [copy it into the inbox](importing.md#without-the-web-app).

## Tell tealeaves about the proxy

Set `API_TRUSTED_PROXIES` to the address the proxy connects from. tealeaves then believes the proxy's `X-Forwarded-*`
headers, and refuses every request that doesn't come from it with 403, so nobody can go around the proxy.

| Where the proxy runs | Reach the web app at | `API_TRUSTED_PROXIES` |
| --- | --- | --- |
| On the same machine, outside Docker | `127.0.0.1:8080` | The gateway of tealeaves' Docker network, such as `172.18.0.1` |
| In Docker on the same machine | `api:8080`, once the proxy has joined the network `tealeaves_default` | That network's range, such as `172.18.0.0/16` |
| On another machine | The server's address and port 8080, with `API_BIND` set to that address | The proxy's address |

This prints the gateway and the range:

```bash
docker network inspect tealeaves_default -f '{{range .IPAM.Config}}{{.Gateway}} {{.Subnet}}{{end}}'
```

Docker can pick another range when the network is made again, for example after `docker compose down`. If every page
then answers 403, look again. To see which address a refused request came from, look for "not through the signing-in
proxy" in `docker compose logs api`.

Several addresses or ranges go in one line with commas between them. `127.0.0.1` never needs to be listed.

### If the proxy signs people in

Some proxies check a sign-in of their own before they pass a request on (forward auth). Set `API_AUTH_HEADER` to a header
the proxy adds once someone has signed in, such as `X-Forwarded-User`, and requests without it are refused too. It needs
`API_TRUSTED_PROXIES`: without it, anyone on the network could send the header, so the app stops at start and says so.
tealeaves still asks for its own sign-in. To have one sign-in instead, use [single sign-on](signing-in.md#single-sign-on).

## Examples

Each one serves `tealeaves.example.com` from a proxy on the same machine, outside Docker. For one in Docker, write
`api:8080` in place of `127.0.0.1:8080`.

### nginx

```nginx
server {
    listen 443 ssl;
    server_name tealeaves.example.com;
    ssl_certificate     /etc/ssl/tealeaves.example.com.pem;
    ssl_certificate_key /etc/ssl/tealeaves.example.com.key;

    client_max_body_size 4g;         # the default, 1 MB, refuses most exports
    proxy_request_buffering off;     # pass an upload on as it arrives

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 300s;     # checking a large export after its upload can take a while
    }
}
```

If the proxy listens on a port other than 443, use `$http_host` in place of `$host`, which leaves the port out.

### Caddy

```caddyfile
tealeaves.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

Caddy sends all three headers, has no limit on uploads, and gets the certificate itself.

### Traefik

In the static configuration, let a request take longer than the default 60 seconds, or a slow upload is cut off:

```yaml
entryPoints:
  websecure:
    address: ":443"
    transport:
      respondingTimeouts:
        readTimeout: 600s
```

In a dynamic configuration file:

```yaml
http:
  routers:
    tealeaves:
      rule: Host(`tealeaves.example.com`)
      entryPoints: [websecure]
      service: tealeaves
      tls: {}                        # or your certificate resolver
  services:
    tealeaves:
      loadBalancer:
        servers:
          - url: http://127.0.0.1:8080
```

Traefik sends all three headers and has no limit on the size of a request.

## The MCP server

AI clients on other devices need the [MCP server](outside-models-and-mcp.md#connect-an-ai-client) behind the proxy too,
with a host name of its own and port 8081 as the target. Copy the example you use and change those two. Then set:

```bash
MCP_ALLOWED_HOSTS=tealeaves-mcp.example.com
MCP_TRUSTED_PROXIES=172.18.0.1
TEALEAVES__MCP__PUBLIC_URL=https://tealeaves-mcp.example.com/mcp
```

- `MCP_ALLOWED_HOSTS` is the name clients use, as it is in the `Host` header: with no `https://`, and with a port only
    when it isn't 443. Any other name is refused with 421. The line replaces the default, so add `127.0.0.1:8081` to it if
    something on the server connects directly.
- `MCP_TRUSTED_PROXIES` is the proxy's address, found as above. Here it only makes the limit on wrong tokens count each
    client by its own address. Direct requests aren't refused, but each one still needs a token.
- A token that may [search your messages](outside-models-and-mcp.md#let-an-app-search-your-messages) for a model on your own network is refused when the
    proxy's `X-Forwarded-For`, or another header that names the client, has an address outside your home network. Have the proxy send that header.
- `TEALEAVES__MCP__PUBLIC_URL` is the address the Apps page shows for you to copy.
- If the proxy signs people in, leave the MCP host out of that: an AI client can't fill in a sign-in page. Its token
    is its sign-in.

## What the proxy's log can hold

The part of an address after the question mark can hold what you searched for, such as `/people?q=...`, and the name of a
person or a chat in what a page says after a change. tealeaves leaves that part out of its own log. Many proxies write the
whole address to their access log. If others can read that log, or it is sent elsewhere, switch it off for this host name or
set its format to leave the query out.

## Check it

1. Open `https://tealeaves.example.com` and sign in.
2. Save any setting. If the form is refused, the `Host` header isn't passed on.
3. From another device, open the server's own address on port 8080. It shouldn't answer, or it should say "Forbidden".

If something doesn't work, see [troubleshooting](troubleshooting.md#behind-a-reverse-proxy).
