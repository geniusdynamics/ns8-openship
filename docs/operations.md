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
      "enable_local_hosting": false
    }'

Only `host` is required; the other fields have defaults
(`http2https=true`, `lets_encrypt=false`, `openship_public_url=https://<host>`,
`trust_proxy=true`, `mail_enabled=false`, `enable_local_hosting=false`).

| Setting | Meaning |
|---------|---------|
| `host` | FQDN served by NS8 Traefik towards the OpenShip dashboard |
| `http2https` | Redirect HTTP to HTTPS on the Traefik route |
| `lets_encrypt` | Request a Let's Encrypt certificate for `host` |
| `openship_public_url` | Exact browser origin. Wrong value: login fails with `403 ORIGIN_REJECTED` |
| `trust_proxy` | Trust the client IP forwarded by Traefik (per-client rate limits) |
| `mail_enabled` | Record the mail engine/webmail preference; v1 does not wire it |
| `enable_local_hosting` | Mount the module's Podman socket in the API so OpenShip can deploy containers on this node |
| `additional_domains` | Other host names routed by Traefik to the dashboard (one certificate each); empty by default |

The dashboard is published through Traefik at `https://<host>`; the API is
reachable on the node only, at `127.0.0.1:<API_TCP_PORT>`.

## Get the configuration

    api-cli run module/openship1/get-configuration --data '{}'

Secrets are never returned.

## Status, logs and debug

    runagent -m openship1 systemctl --user status openship.service \
        postgres-app.service redis-app.service api.service dashboard.service
    runagent -m openship1 podman pod ps
    runagent -m openship1 podman ps --format '{{.Names}} {{.Status}}'
    runagent -m openship1 journalctl --user -u api -u dashboard -f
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
