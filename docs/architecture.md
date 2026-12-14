# Architecture

The module packages the **self-hosted OpenShip 2.1.0 control plane** as a
rootless NethServer 8 module instance. The upstream reference is
`docker/docker-compose.yml` of the OpenShip repository (the root
`docker-compose.yml` is the SaaS control plane and is not used here).

## Containers

One rootless Podman pod per instance, named `openship`:

| Container   | Image                                      | Listens | Notes |
|-------------|--------------------------------------------|---------|-------|
| `postgres-app` | `docker.io/postgres:16.16-alpine`        | 5432    | `PGDATA=/var/lib/postgresql/data/pgdata`, user and database `openship` |
| `redis-app` | `docker.io/redis:7.4.7-alpine`              | 6379    | `--appendonly yes`, queue, cache and rate limit |
| `api`       | `ghcr.io/oblien/openship-api:2.1.0`         | 4000    | `PORT=4000`, migrates PostgreSQL on boot |
| `dashboard` | `ghcr.io/oblien/openship-dashboard:2.1.0`   | 3001    | `PORT=3001`, `HOSTNAME=0.0.0.0`, `INTERNAL_API_URL=http://api:4000` |

All containers share the pod network namespace: they reach each other on
`127.0.0.1`. The upstream compose file uses service DNS names (`postgres`,
`redis`, `api`); the module keeps those exact values in the environment and
maps the names to `127.0.0.1` in the containers' `/etc/hosts` with
`--add-host`, so `DATABASE_URL`, `REDIS_URL` and `INTERNAL_API_URL` are the
same strings as upstream.

### Optional mail engine

With `mail_enabled`, `mail.service` starts the `db` and `mail` services of the
manifest written by OpenShip's mail setup (`mail_manifest_path`, default
`/var/lib/openship/mail/compose.yaml`) in the same pod. The image, env files,
environment and volumes come from the manifest: the module pins no mail engine
version. The manifest database normally listens on 5432, which the OpenShip
PostgreSQL already owns in the pod, so it is moved to another loopback port
(5433 by default) and the engine gets `OPENSHIP_MAIL_DB_PORT`, which its
entrypoint reconciles into the Postfix/Dovecot/Amavis/iRedAPD configuration.
Per-container `hostname`/`network_mode` are ignored: the pod owns those
namespaces. Disabling mail stops the unit and removes the containers.

The pod also publishes the TCP ports of the manifest's `mail` service (the
standard mail ports 25, 110, 143, 465, 587, 993, 995 when it declares none).
`configure-module/40configure_mail` stores them in `MAIL_POD_PORTS` and opens
them on the node firewall through `agent.add_public_service` (authorization
`node:fwadm`); `bin/create-pod` adds one `--publish` per entry when the pod is
created. A pod shares one network namespace, so the engine binds the ports
inside it and the pod forwards them on the node - the pattern of ns8-mailcow,
with pasta keeping the client addresses (slirp4netns uses its own port
handler). With mail disabled nothing is published or opened.

## Ports and routing

The module reserves **three TCP ports** (`org.nethserver.tcp-ports-demand=3`,
read from `TCP_PORTS` in `configure-module/05ports`):

| Port | Environment variable | Use |
|------|----------------------|-----|
| 0 | `DASHBOARD_TCP_PORT` | published as `127.0.0.1:<port>:3001`, the NS8 Traefik route target |
| 1 | `API_TCP_PORT` | published as `127.0.0.1:<port>:4000`, debugging and future NS8 routes |
| 2 | `EDGE_TCP_PORT` | reserved, **not published in v1** |

No other port is published on a public interface by default. NS8 Traefik
terminates TLS for the dashboard host and forwards to
`http://127.0.0.1:<dashboard port>`; the API is reached by the dashboard
inside the pod. The route is created by `configure-module/20configure_traefik`
with `http2https` and `lets_encrypt` from the configuration.

With the mail integration enabled only, the pod additionally publishes the
mail ports of the manifest on every address of the node (see the mail engine
section and `docs/operations.md`): NS8 lowers
`net.ipv4.ip_unprivileged_port_start`, so the rootless module user binds 25,
110, 143, 465, 587, 993 and 995. The list is not a fixed part of the unit: it
comes from the manifest at configure time.

### Additional domains

`additional_domains` (default `[]`) adds one NS8 Traefik route per host,
named `<MODULE_ID>-domain-<sanitized domain>`, all pointing to the dashboard
port with the same `http2https`/`lets_encrypt` settings. Domains are
lower-cased, deduplicated and validated (LDH labels); the main host is
ignored. Routes of domains removed from the list are deleted on configure,
and all of them are deleted by `destroy-module`. Traefik terminates TLS for
them exactly as for the main host (the ns8-wikijs/ns8-typo3 model).

### Why no edge in v1

Upstream runs `openship-edge` (OpenResty) with **host networking** bound to
80/443 to route deployed applications and manage certificates. A rootless NS8
module user cannot bind 80/443, and those ports belong to NS8 Traefik anyway.
The edge therefore does not run in this version: the pod is already prepared
for it (reserved `EDGE_TCP_PORT`, `openship-data` volume), and application
routing will be implemented with NS8 HTTP routes towards the application
ports, or with the edge on the reserved high port behind Traefik.

## Secrets

Generated once by `imageroot/bin/write-env-files` with
`secrets.token_hex(32)` (PostgreSQL password: 16 bytes):

- `state/database.env` (0600): `POSTGRES_USER`, `POSTGRES_DB`,
  `POSTGRES_PASSWORD`, `PGDATA`
- `state/openship.env` (0600): `BETTER_AUTH_SECRET`, `INTERNAL_TOKEN`

The derived `state/api.env` and `state/dashboard.env` (0600) are rebuilt from
them on every configure. Secrets are never written to the module environment
(Redis), never on a command line and never returned by `get-configuration`.
`api.env` holds `DATABASE_URL` with the PostgreSQL password, so it is written
as a file too and injected with `--env-file`.

## Storage

| Volume | Mounted in | Backed up |
|--------|------------|-----------|
| `postgres-data` | `postgres-app:/var/lib/postgresql/data` | no: `state/openship.pg_dump` is the consistent copy |
| `redis-data` | `redis-app:/data` | no: queue and cache are disposable |
| `openship-data` | `api:/var/lib/openship`, mail engine mounts | yes: routing/static state for the future edge and the optional mail data |

## Configuration environment

Non-secret settings live in the module environment (Redis hash and
`state/environment`): `TRAEFIK_HOST`, `TRAEFIK_HTTP2HTTPS`,
`TRAEFIK_LETS_ENCRYPT`, `OPENSHIP_PUBLIC_URL`, `TRUST_PROXY`, `MAIL_ENABLED`,
`MAIL_MANIFEST_PATH`, `LOCAL_HOSTING_ENABLED`, `OPENSHIP_REQUIRE_REDIS`,
`OPENSHIP_DOCKER_BUILD_DRIVER`, `OPENSHIP_ALLOW_HOST_BIND_MOUNTS`,
`DASHBOARD_TCP_PORT`, `API_TCP_PORT`, `EDGE_TCP_PORT`.

`OPENSHIP_PUBLIC_URL` must be the exact browser origin (default
`https://<host>`): otherwise OpenShip refuses login with `403 ORIGIN_REJECTED`.
`TRUST_PROXY=true` (default) makes OpenShip trust the client IP forwarded by
NS8 Traefik, so rate limits apply per client.

`OPENSHIP_REQUIRE_REDIS` (default `true`) forces the Redis-backed job runner,
cache and rate limiter; `false` re-enables the in-memory fallback.
`OPENSHIP_DOCKER_BUILD_DRIVER` is `docker` (default: build in the connected
engine, native layers) or `cloud` (protected build workers).
`OPENSHIP_ALLOW_HOST_BIND_MOUNTS=true` lets deployments bind host paths: it
trusts every deployment author with host access and is written to `api.env`
only when enabled.

`MAIL_ENABLED=1` runs the optional mail engine prepared by OpenShip's mail
setup; `MAIL_MANIFEST_PATH` is the Compose manifest it wrote
(`/var/lib/openship/mail/compose.yaml` by default, i.e. inside the
`openship-data` volume). `MAIL_POD_PORTS` holds the port mappings the pod
publishes while mail is enabled (`25:25,587:587,...`), computed from the
manifest. `configure-module` refuses to enable mail when the manifest is
missing.

## Local hosting

With `enable_local_hosting` the module user's Podman socket
(`$XDG_RUNTIME_DIR/podman/podman.sock`) is mounted in the `api` container at
`/var/run/docker.sock`, with `--security-opt=label=disable` and no SELinux
relabel, as in ns8-mailcow's `dockerapi` container. `configure-module`
enables `podman.socket` when the toggle is on and disables it when off. The
API container is privileged through that socket: enable it only on a trusted
node.

## Backup and restore

- `imageroot/etc/state-include.conf`: the env files, the PostgreSQL dump and
  the `openship-data` volume (`state/environment` is always included by the
  core). With mail enabled, `configure-module` adds the manifest paths that
  live under the volume to a managed block at the end of the file; paths
  outside it (mail certificates in `/etc/letsencrypt`) are the
  administrator's backup responsibility.
- `imageroot/bin/module-dump-state` writes `openship.pg_dump` with
  `pg_dump --format=c`; `module-cleanup-state` removes it after the backup.
- `restore-module`: `06copyenv` restores the non-secret environment,
  `30write_env_files` rebuilds the derived env files, `40restore_database`
  loads the dump into a fresh PostgreSQL volume with an ephemeral container,
  `50configure` runs `configure-module` (Let's Encrypt stays off) and
  `80start_services` starts the units.
- `clone-module`: the core copies state and volumes; `50configure` runs
  `configure-module` to rewrite ports, route and env files.
