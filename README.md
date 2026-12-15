# ns8-openship

[OpenShip](https://openship.io) for [NethServer 8](https://github.com/NethServer/ns8-core):
a self-hosted platform to build, deploy and run applications and databases on
your own servers, packaged as a rootless NS8 module.

This module runs the self-hosted control plane of OpenShip 2.1.1: the
dashboard (served by NS8 Traefik), the API, PostgreSQL and Redis, in one
rootless Podman pod. See [docs/architecture.md](docs/architecture.md) and
[docs/operations.md](docs/operations.md).

## Install

    add-module ghcr.io/geniusdynamics/openship:latest 1

## Configure

From the module UI, or:

    api-cli run module/openship1/configure-module --data '{
      "host": "openship.example.org",
      "http2https": true,
      "lets_encrypt": false,
      "openship_public_url": "https://openship.example.org"
    }'

| Setting | Default | Meaning |
|---------|---------|---------|
| `host` | required | FQDN of the dashboard, routed by NS8 Traefik |
| `http2https` | `true` | Redirect HTTP to HTTPS |
| `lets_encrypt` | `false` | Request a Let's Encrypt certificate |
| `openship_public_url` | `https://<host>` | Exact browser origin (login fails with 403 `ORIGIN_REJECTED` if wrong) |
| `trust_proxy` | `true` | Trust the client IP forwarded by Traefik |
| `mail_enabled` | `false` | Run the mail engine prepared by OpenShip's mail setup (requires its manifest) |
| `mail_manifest_path` | `/var/lib/openship/mail/compose.yaml` | Compose manifest written by OpenShip's mail setup |
| `enable_local_hosting` | `false` | Mount the module's Podman socket so OpenShip can deploy containers on this node |
| `require_redis` | `true` | Force the Redis-backed job runner, cache and rate limiter |
| `docker_build_driver` | `docker` | `docker` builds in the connected engine, `cloud` uses protected workers |
| `allow_host_bind_mounts` | `false` | Allow host bind mounts: trusts every deployment author with host access |
| `additional_domains` | `[]` | Other host names routed by NS8 Traefik to the dashboard |

## Get configuration

    api-cli run module/openship1/get-configuration --data '{}'

## Backup, restore, clone

Backups are configured in the NS8 UI. They include the PostgreSQL dump, the
env files with the secrets and the `openship-data` volume. See
[docs/operations.md](docs/operations.md#backup-and-restore).

## Update and remove

    api-cli run update-module --data '{"module_url":"ghcr.io/geniusdynamics/openship:latest","instances":["openship1"],"force":true}'
    remove-module --no-preserve openship1

## Build and publish

`build-images.sh` builds the module image with the UI and publishes it to
`ghcr.io/geniusdynamics/openship`. The upstream images are pinned there in
`org.nethserver.images`.

## Testing

The Robot Framework suite in `tests/` runs on a throwaway NS8 node:

    ./test-module.sh <NODE_ADDR> ghcr.io/geniusdynamics/openship:latest

It covers install, configure, get-configuration, secrets permissions,
dashboard health through Traefik, API health, local hosting on/off, the mail
toggle (on without a manifest is refused, then off, with no public service
left behind), a cluster backup with restore (`replace`) and removal. The mail
engine with a real manifest needs OpenShip's mail setup and a mail host name
with DNS, so it is not part of CI (see
[docs/operations.md](docs/operations.md#mail-engine-and-webmail-optional)).
