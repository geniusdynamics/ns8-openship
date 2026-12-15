# Operations

## Install

    add-module ghcr.io/geniusdynamics/openship:latest 1

The output is the instance id, for example `{"module_id": "openship1", ...}`.
This module runs rootless Podman: no root access is needed.

## Configure

From the module UI (Settings) or with:

    api-cli run module/openship1/configure-module --data '{
      "host": "openship.example.org",
      "http2https": true,
      "lets_encrypt": true,
      "openship_public_url": "https://openship.example.org",
      "trust_proxy": true,
      "mail_enabled": false,
      "mail_manifest_path": "/var/lib/openship/mail/compose.yaml",
      "enable_local_hosting": false,
      "require_redis": true,
      "docker_build_driver": "docker",
      "allow_host_bind_mounts": false
    }'

Only `host` is required; the other fields have defaults
(`http2https=true`, `lets_encrypt=false`, `openship_public_url=https://<host>`,
`trust_proxy=true`, `mail_enabled=false`,
`mail_manifest_path=/var/lib/openship/mail/compose.yaml`,
`enable_local_hosting=false`, `require_redis=true`,
`docker_build_driver=docker`, `allow_host_bind_mounts=false`). A field that is
not sent keeps its configured value, so an older UI or a clone/restore never
resets an explicit choice.

| Setting | Meaning |
|---------|---------|
| `host` | FQDN served by NS8 Traefik towards the OpenShip dashboard |
| `http2https` | Redirect HTTP to HTTPS on the Traefik route |
| `lets_encrypt` | Request a Let's Encrypt certificate for `host` |
| `openship_public_url` | Exact browser origin. Wrong value: login fails with `403 ORIGIN_REJECTED` |
| `trust_proxy` | Trust the client IP forwarded by Traefik (per-client rate limits) |
| `mail_enabled` | Run the mail engine of OpenShip's mail setup; requires its manifest |
| `mail_manifest_path` | Manifest written by OpenShip's mail setup (`/var/lib/openship/mail/compose.yaml`) |
| `enable_local_hosting` | Mount the module's Podman socket in the API so OpenShip can deploy containers on this node |
| `additional_domains` | Other host names routed by Traefik to the dashboard (one certificate each); empty by default |

### API instance settings

These advanced settings are written to `api.env` and read by the OpenShip API
container. Their names are the upstream ones from the OpenShip 2.1.1
`.env.example`.

| Setting | Env var | Default | Effect | Risk |
|---------|---------|---------|--------|------|
| `require_redis` | `OPENSHIP_REQUIRE_REDIS` | `true` | Forces the Redis-backed job runner, cache and rate limiter; `false` lets OpenShip probe Redis and fall back to in-memory stores | none: Redis runs in the same pod |
| `docker_build_driver` | `OPENSHIP_DOCKER_BUILD_DRIVER` | `docker` | `docker` builds in the connected Docker engine and keeps native layers; `cloud` uses the protected build workers | none |
| `allow_host_bind_mounts` | `OPENSHIP_ALLOW_HOST_BIND_MOUNTS` | `false` | Lets deployments use host/relative bind mounts; the key is written only when enabled | **Trusts every deployment author with host access**: a deployed app can bind any host path the API container can read. Enable only when every author and linked repository is trusted. |

The dashboard is published through Traefik at `https://<host>`; the API is
reachable on the node only, at `127.0.0.1:<API_TCP_PORT>`.

## Get the configuration

    api-cli run module/openship1/get-configuration --data '{}'

Secrets are never returned.

## Mail engine and webmail (optional)

OpenShip's mail setup prepares the mail engine on the host: its image, private
PostgreSQL, mailbox storage, DKIM keys, certificates and the users of the
domains. The module does not create any of that. It only runs the `mail` and
`db` services of the Compose manifest the setup wrote, inside the OpenShip
pod, and stops and removes them when the integration is disabled.

Prerequisites:

1. In the OpenShip dashboard run **Emails → Set up mail** for the domain and
   complete its DNS and certificate steps. It writes
   `/var/lib/openship/mail/compose.yaml` (inside the OpenShip data volume) and
   the env files the manifest references.
2. Publish the DNS records of the domain: MX to the mail host, SPF, DKIM and
   DMARC, plus a PTR record for the sending address. The OpenShip dashboard
   shows the exact records; they are what external receivers check.
3. Keep the mail certificates under `/etc/letsencrypt` on the node: the
   manifest mounts that directory read-only in the engine. If they live
   elsewhere, adapt the manifest.

Then enable **Mail integration** in Settings and keep (or change) the manifest
path. If the toggle is on and the manifest does not exist, `configure-module`
fails with an explicit error and nothing is started. A path under
`/var/lib/openship` is read through the `openship-data` volume; any other
absolute path is read as is on the node.

Do not run a second copy of the same Compose project on the host against the
same data directories: the module starts the manifest services itself, under
the module user (the same container names are replaced).

What the module does:

- starts the `db` and `mail` services with the image, environment, env files
  and volumes of the manifest - it pins no mail engine version of its own;
- publishes the TCP ports of the `mail` service on the OpenShip pod and opens
  them on the node firewall (see [Ports, DNS and firewall](#ports-dns-and-firewall));
- moves the mail database to another loopback port when the manifest uses
  5432, which belongs to the OpenShip PostgreSQL of the same pod; the engine
  reconciles its configuration through `OPENSHIP_MAIL_DB_PORT`;
- stops and removes the containers when the toggle is disabled, and closes
  the ports again;
- backs up the manifest data that lives under the module home with the
  `openship-data` volume (see Backup and restore).

What it does not manage: mail users, domains, aliases, DKIM keys, certificates
and webmail. Webmail is a separate OpenShip webmail app: deploy and route it
from OpenShip. The mail engine itself decides which ports it listens on; the
module publishes and opens the ones the manifest declares.

### Ports, DNS and firewall

With mail enabled the module publishes the TCP ports of the `mail` service
(the `ports:` entries of the manifest) on the OpenShip pod and opens the same
host ports on the node firewall. When the service declares none, the standard
mail ports of ns8-mail are used: 25 (SMTP), 110 (POP3), 143 (IMAP),
465 (SMTPS), 587 (submission), 993 (IMAPS) and 995 (POP3S). A port bound to
`127.0.0.1`/`::1` in the manifest is published on loopback only and never
opened; UDP entries are ignored (only TCP is opened); the ports of the OpenShip
services of the pod (3001, 4000, 5432, 6379) are never forwarded. Equal port
ranges are published entry by entry.

The engine runs in the OpenShip pod, which shares one network namespace: the
engine binds the ports inside the pod and the pod forwards them on the node
(`bin/create-pod` reads `MAIL_POD_PORTS` from the module environment). NS8
lowers `net.ipv4.ip_unprivileged_port_start`, so the rootless module user can
bind 25 and the other ports below 1024. With pasta (Podman 5+) the engine sees
the real client addresses; with slirp4netns the pod uses its own port handler
for the same reason. After changing the `ports:` of the manifest, configure
the module again: the pod publishes are recreated then.

The module declares the `node:fwadm` authorization. The public service is
named after the instance:

    firewall-cmd --info-service=openship1     # the opened ports
    ss -Hltn 'sport = :25'                    # what actually listens

DNS records of the mail domain (the OpenShip dashboard shows the exact
values):

- **MX** of the domain points to the mail host name, whose A/AAAA record is the
  public address of this node;
- **SPF** (`v=spf1 mx -all` or the dashboard value) authorizes the node;
- **DKIM** (a TXT record per selector, from OpenShip's mail setup) signs the
  outgoing mail;
- **DMARC** (`_dmarc` TXT) tells receivers what to do with failures;
- a **PTR** record of the node's public address matching the mail host name,
  for receivers that reject forward-confirmed reverse DNS mismatches.

What is exposed: every TCP port the manifest publishes (the standard mail
ports above when it publishes none), on all addresses of the node, as long as
mail is enabled. To close them, disable **Mail integration** in Settings (or
run `configure-module` with `"mail_enabled": false`): the engine stops, its
containers are removed, the public service is removed and the pod is recreated
without the mail ports. Removing the module closes them too.

Only one mail server can bind a given port on a node: if ns8-mail or another
MTA already listens on 25, the OpenShip pod fails to start (the whole instance,
not only mail). Check before enabling mail, and do not enable mail on several
OpenShip instances of the same node.

The enabled path cannot run in CI: it needs the real manifest written by
OpenShip's mail setup and a mail host name with DNS. The Robot suite covers the
disabled path only: configure with mail off succeeds and leaves no public
service behind.

A manifest that mounts data outside the module home is not covered by the NS8
backup: those paths are the administrator's backup responsibility. The
configure step lists them in `state/mail/external-mounts` and in the journal.

## Status, logs and debug

    runagent -m openship1 systemctl --user status openship.service \
        postgres-app.service redis-app.service api.service dashboard.service mail.service
    runagent -m openship1 podman pod ps
    runagent -m openship1 podman ps --format '{{.Names}} {{.Status}}'
    runagent -m openship1 journalctl --user -u api -u dashboard -f
    runagent -m openship1 journalctl --user -u mail -f
    runagent -m openship1 podman logs -f api

Open a shell in the instance:

    runagent -m openship1

The state directory (`/home/openship1/.config/state`) holds
`environment`, `database.env`, `openship.env`, `api.env`, `dashboard.env`
and `restore/` during a restore.

Check the API inside the pod:

    runagent -m openship1 podman exec api \
        node -e "fetch('http://127.0.0.1:4000/api/health').then(r=>console.log(r.status))"

Check PostgreSQL:

    runagent -m openship1 podman exec postgres-app \
        psql -U openship -d openship -c '\dt'

## Backup and restore

Configure a backup repository and a backup for the instance in the NS8 UI
(or `cluster/add-backup`). The backup runs `module-dump-state` first: the
PostgreSQL dump `openship.pg_dump` is saved together with `database.env`,
`openship.env` and the `openship-data` volume. `postgres-data` and
`redis-data` are not saved (see `docs/architecture.md`).

The optional mail engine keeps its data under `/var/lib/openship/mail`, inside
the `openship-data` volume, so it is saved too; configure-module also adds the
manifest paths it finds there to a managed block of `state-include.conf`.
Mounts outside the module home are not saved: back them up yourself (the
mail certificates under `/etc/letsencrypt` are the usual case).

Restore with `cluster/restore-module` (`replace: true` replaces the instance
with a new one):

    api-cli run cluster/restore-module --data '{
      "repository": "<repository-id>",
      "path": "openship/<module-uuid>",
      "snapshot": "",
      "node": 1,
      "replace": true
    }'

The restore loads the dump into a fresh PostgreSQL volume, restores the
secrets, reconfigures the Traefik route (without requesting a certificate)
and starts the services. If the backup has no dump, the instance starts with
an empty database and OpenShip migrates it.

Clone an instance with `cluster/clone-module`: the core copies the state and
the volumes, then the module reconfigures ports, route and env files. The
database volume is copied while the source runs: for a guaranteed consistent
database use a backup and `restore-module` instead.

## Metrics

`export-metrics` prints Prometheus text format through the NS8 node
exporter (no open port):

    openship_module_info 1
    openship_module_configured 1
    openship_containers_running 4
    openship_containers_total 4

Disable per instance:

    redis-exec HSET module/openship1/metrics enabled 0   # off
    redis-exec HSET module/openship1/metrics enabled 1   # on

or globally with `METRICS_ENABLED=0` in the module environment.

## Update

    api-cli run update-module --data '{"module_url":"ghcr.io/geniusdynamics/openship:latest","instances":["openship1"],"force":true}'

`update-module.d/20restart` restarts the pod and its containers. The
PostgreSQL and Redis images keep their major versions; OpenShip migrates the
database on boot.

## Remove

    remove-module --no-preserve openship1

Use `--preserve` to keep the volumes and the configuration.

## Troubleshooting

- **Login fails with 403 `ORIGIN_REJECTED`**: `openship_public_url` is not the
  exact origin the browser uses (scheme, host, optional port). Fix it and
  reconfigure; the API container is recreated with the new `api.env`.
- **Dashboard 502 through Traefik**: check `dashboard.service` and
  `podman exec dashboard node -e "fetch('http://127.0.0.1:3001/login').then(r=>console.log(r.status))"`.
  The route target is `DASHBOARD_TCP_PORT` (`get-configuration` does not show
  it; read `state/environment`).
- **API restarts**: `podman logs api`; a missing `INTERNAL_TOKEN` or an
  unreachable PostgreSQL refuse to boot. Check `postgres-app.service` and
  `podman exec postgres-app pg_isready -h 127.0.0.1 -U openship`.
- **Local hosting does not work**: `enable_local_hosting` must be on and
  `systemctl --user is-active podman.socket` must print `active`; check the
  socket inside the API with
  `podman exec api test -S /var/run/docker.sock`. A missing socket path is
  mounted as an empty directory by Podman, so the container operation fails
  later in the transport: verify the toggle.
- **Port conflicts**: the three TCP ports are reserved by the node
  (`org.nethserver.tcp-ports-demand=3`) and appear in `state/environment` as
  `TCP_PORTS`/`DASHBOARD_TCP_PORT`/`API_TCP_PORT`; do not edit them by hand.
- **The instance does not start after enabling mail**: another service of the
  node holds a mail port, usually 25 of ns8-mail or another MTA
  (`ss -Hltn 'sport = :25'`). `journalctl --user -u openship` shows the Podman
  publish error. Stop the other mail server or reconfigure with
  `"mail_enabled": false` (that removes the ports and the public service) and
  start the instance again.
