#!/usr/bin/env python3

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Shared helpers for the optional OpenShip mail engine.

OpenShip's own mail setup prepares the mail engine on the host and writes a
Compose manifest, by default /var/lib/openship/mail/compose.yaml. In this
module /var/lib/openship is the openship-data Podman volume, so the manifest
and the mail data are addressed through the volume mountpoint on the host.

This module never creates mail users, domains or certificates. It reads the
manifest and runs its `db` and `mail` services as the manifest defines them
(image, environment, env files, volumes) inside the OpenShip pod. The only
adaptation is the database port: the pod already runs the OpenShip PostgreSQL
on 5432, so the mail database moves to another loopback port and the engine is
told about it through OPENSHIP_MAIL_DB_PORT, which its entrypoint reconciles
into the daemon configuration. The TCP ports the `mail` service publishes are
published by the pod (it shares the engine's network namespace) and opened on
the node firewall.
"""

import json
import os
import re
import shlex
import subprocess
import sys

DEFAULT_MANIFEST_PATH = "/var/lib/openship/mail/compose.yaml"
# Path prefix of the API container: it is the openship-data volume here.
DATA_PREFIX = "/var/lib/openship"
DATA_VOLUME = "openship-data"
# Start order: the database before the engine (the manifest depends_on).
MAIL_SERVICES = ("db", "mail")
# The port the mail database listens on inside the pod. 5432 belongs to the
# OpenShip PostgreSQL of the same pod.
DEFAULT_DB_PORT = 5432
POD_DB_PORT = 5433

# Ports of a standard mail server, as opened by ns8-mail: used when the
# manifest's mail service publishes none.
STANDARD_MAIL_PORTS = (25, 110, 143, 465, 587, 993, 995)
# Host addresses that keep a port local to the node.
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
# A Compose port range larger than this is refused rather than opened whole.
MAX_RANGE_PORTS = 128
# Ports of the OpenShip services of the same pod (dashboard, API, PostgreSQL,
# Redis): a mail port must never forward to them.
POD_SERVICE_PORTS = (3001, 4000, 5432, 6379)

BACKUP_BEGIN = "# BEGIN openship-mail (managed by configure-module, do not edit)"
BACKUP_END = "# END openship-mail"

VAR_RE = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))"
)


class ManifestError(Exception):
    """A mail manifest problem the administrator can fix."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def log(message):
    print(message, file=sys.stderr)


#
# Paths: /var/lib/openship inside the API container is the data volume here.
#


def state_volume_dir():
    """Host mountpoint of the openship-data volume."""
    try:
        proc = subprocess.run(
            ["podman", "volume", "inspect", DATA_VOLUME, "--format", "{{.Mountpoint}}"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    # Same default location as rootless Podman (the module is rootless).
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return os.path.join(data_home, "containers", "storage", "volumes", DATA_VOLUME, "_data")


def map_data_path(path, volume_dir):
    """Translate an API-container path below /var/lib/openship to the host."""
    path = os.path.normpath(path)
    if path == DATA_PREFIX:
        return volume_dir
    if path.startswith(DATA_PREFIX + "/"):
        return os.path.join(volume_dir, path[len(DATA_PREFIX) + 1:])
    return path


def resolve_data_path(path, volume_dir, must_exist=False):
    """Host path of a manifest path, read through the openship-data volume.

    A path that exists on the host wins (an administrator who placed the
    manifest somewhere else), otherwise /var/lib/openship/... is mapped into
    the volume. Returns None when must_exist is set and nothing exists.
    """
    if not path:
        return None
    path = os.path.normpath(os.path.expanduser(path))
    if os.path.exists(path):
        return path
    mapped = map_data_path(path, volume_dir)
    if mapped != path and (not must_exist or os.path.exists(mapped)):
        return mapped
    if must_exist:
        return None
    return mapped


def is_within(path, directory):
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(directory)]) == os.path.abspath(directory)
    except ValueError:
        return False


#
# Manifest reading and Compose interpolation.
#


def manifest_env(manifest, manifest_path):
    """Process environment plus the .env next to the manifest, as Compose."""
    env = dict(os.environ)
    dotenv = os.path.join(os.path.dirname(manifest_path), ".env")
    try:
        with open(dotenv, encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except OSError:
        pass
    return env


def expand(text, env):
    """Compose-style ${VAR}, ${VAR:-default}, ${VAR-default}, $VAR."""

    def replace(match):
        name = match.group(1) or match.group(4)
        operator = match.group(2)
        default = match.group(3) or ""
        value = env.get(name)
        if operator in (":-", ":"):
            return value if value else default
        if operator == "-":
            return value if value is not None else default
        if operator in (":?", "?"):
            if not value:
                raise ManifestError(
                    "mail_manifest_invalid",
                    f"The mail manifest needs the variable {name}: {default}",
                )
            return value
        if operator == ":+":
            return default if value else ""
        if operator == "+":
            return default if value is not None else ""
        return value if value is not None else match.group(0)

    return VAR_RE.sub(replace, str(text))


def parse_manifest_text(text):
    # The OpenShip mail setup writes JSON (valid YAML) to compose.yaml, so a
    # JSON parse covers it even without PyYAML.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    try:
        import yaml
    except ImportError:
        raise ManifestError(
            "mail_manifest_invalid",
            "The mail manifest is not JSON and PyYAML is not available to parse it",
        )
    try:
        return yaml.safe_load(text)
    except Exception as exc:  # yaml.YAMLError, and anything else a bad file raises
        raise ManifestError("mail_manifest_invalid", f"Cannot parse the mail manifest: {exc}")


def load_manifest(manifest_path):
    try:
        with open(manifest_path, encoding="utf-8") as fp:
            text = fp.read()
    except OSError as exc:
        raise ManifestError("mail_manifest_missing", f"Cannot read the mail manifest {manifest_path}: {exc}")
    manifest = parse_manifest_text(text)
    if not isinstance(manifest, dict):
        raise ManifestError("mail_manifest_invalid", "The mail manifest is not a Compose mapping")
    services = manifest.get("services")
    if not isinstance(services, dict):
        raise ManifestError("mail_manifest_invalid", "The mail manifest has no services mapping")
    for name in MAIL_SERVICES:
        service = services.get(name)
        if not isinstance(service, dict):
            raise ManifestError(
                "mail_manifest_invalid",
                f"The mail manifest has no '{name}' service: it must come from OpenShip's mail setup",
            )
        if not isinstance(service.get("image"), str) or not service["image"].strip():
            raise ManifestError(
                "mail_manifest_invalid", f"The '{name}' service of the mail manifest has no image"
            )
    return manifest


def as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def env_file_paths(service):
    paths = []
    for entry in as_list(service.get("env_file")):
        if isinstance(entry, dict):
            path = entry.get("path")
        else:
            path = entry
        if path:
            paths.append(str(path))
    return paths


def environment_items(service, env):
    """[(key, value)] of a Compose environment mapping or list."""
    environment = service.get("environment")
    items = []
    if isinstance(environment, dict):
        for key, value in environment.items():
            key = str(key)
            if value is None:
                # Compose: inherit from the host, or leave it unset.
                if key in env:
                    items.append((key, env[key]))
            else:
                items.append((key, expand(value, env)))
    elif isinstance(environment, list):
        for entry in environment:
            entry = str(entry)
            if "=" in entry:
                key, value = entry.split("=", 1)
                items.append((key, expand(value, env)))
            elif entry in env:
                items.append((entry, env[entry]))
    return items


def command_list(value, env):
    if value is None:
        return None
    if isinstance(value, list):
        return [expand(item, env) for item in value]
    return shlex.split(expand(value, env))


def parse_port(entry):
    """(host_ip, host_port, container_port) of a Compose short port entry."""
    entry = str(entry).split("/")[0]
    parts = entry.rsplit(":", 2)
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return None, parts[0], parts[1]
    return None, None, parts[0]


def manifest_db_port(service):
    """Loopback port the manifest uses for its private PostgreSQL."""
    for entry in as_list(service.get("ports")):
        _, host_port, container_port = parse_port(entry)
        if str(container_port) == str(DEFAULT_DB_PORT) and host_port:
            try:
                return int(host_port)
            except ValueError:
                return None
    return None


def pod_db_port(db_service):
    """Port the mail database listens on inside the pod."""
    port = manifest_db_port(db_service)
    # 5432 is the OpenShip PostgreSQL of the same pod. Any other manifest port
    # is kept, so the engine configuration prepared by OpenShip stays valid.
    if not port or port == DEFAULT_DB_PORT:
        return POD_DB_PORT
    return port


#
# Mail ports: published on the pod and opened on the node firewall.
#


def parse_port_entry(entry, env):
    """(host_ip, host_port, container_port, protocol) of a Compose port entry.

    Handles the short syntax ("25", "25:25", "127.0.0.1:25:25", "25/udp",
    "[::1]:25:25") and the long syntax ({target, published, host_ip,
    protocol}). Returns None when the entry is malformed.
    """
    if isinstance(entry, dict):
        container = str(entry.get("target") or "").strip()
        if not container:
            return None
        return (
            str(entry.get("host_ip") or "").strip(),
            str(entry.get("published") or container).strip(),
            container,
            str(entry.get("protocol") or "tcp").lower(),
        )
    text = expand(entry, env).strip()
    protocol = "tcp"
    if "/" in text:
        text, protocol = text.rsplit("/", 1)
        protocol = protocol.lower()
    if text.startswith("["):
        # Bracketed IPv6 host address: [::1]:25:25
        end = text.find("]")
        if end < 0:
            return None
        host_ip = text[1:end]
        parts = text[end + 1:].lstrip(":").split(":")
        if len(parts) == 2:
            return host_ip, parts[0], parts[1], protocol
        if len(parts) == 1:
            return host_ip, "", parts[0], protocol
        return None
    parts = text.split(":")
    if len(parts) == 3:
        return parts[0], parts[1], parts[2], protocol
    if len(parts) == 2:
        return "", parts[0], parts[1], protocol
    if len(parts) == 1 and parts[0]:
        return "", "", parts[0], protocol
    return None


def expand_port_range(spec):
    """[int] of "25" or "25-27"; None for anything else or too wide."""
    spec = str(spec or "").strip()
    if not spec:
        return None
    if "-" not in spec:
        return [int(spec)] if spec.isdigit() else None
    first, last = spec.split("-", 1)
    if not (first.isdigit() and last.isdigit()):
        return None
    first, last = int(first), int(last)
    if last < first or last - first + 1 > MAX_RANGE_PORTS:
        return None
    return list(range(first, last + 1))


def manifest_mail_ports(manifest, env):
    """TCP ports of the manifest's mail service: [(host_ip, host, container)].

    host_ip is "" when the entry binds every address. Non-TCP entries,
    unparseable ranges, entries with a mismatched range and ports of the
    OpenShip services of the pod are skipped with a message. When the service
    publishes no TCP port, the standard mail ports are returned so a mail
    engine that declares none is still reachable.
    """
    service = manifest["services"]["mail"]
    published = []
    seen = set()
    for entry in as_list(service.get("ports")):
        parsed = parse_port_entry(entry, env)
        if parsed is None:
            log(f"Ignoring the malformed mail port {entry}")
            continue
        host_ip, host_port, container_port, protocol = parsed
        if protocol != "tcp":
            log(f"Ignoring the {protocol} mail port {entry}: only TCP ports are opened")
            continue
        host_ports = expand_port_range(host_port or container_port)
        container_ports = expand_port_range(container_port)
        if not host_ports or not container_ports or len(host_ports) != len(container_ports):
            log(f"Ignoring the mail port {entry}: only ports and equal ranges are published")
            continue
        for host, container in zip(host_ports, container_ports):
            if host in POD_SERVICE_PORTS or container in POD_SERVICE_PORTS:
                reserved = host if host in POD_SERVICE_PORTS else container
                log(
                    f"Ignoring the mail port {host}:{container}: "
                    f"{reserved} is used by the OpenShip services of the pod"
                )
                continue
            if host in seen:
                continue
            seen.add(host)
            published.append((host_ip, host, container))
    if not published:
        log("The mail manifest publishes no TCP port: using the standard mail ports")
        return [("", port, port) for port in STANDARD_MAIL_PORTS]
    return sorted(published, key=lambda item: item[1])


def publish_spec(host_ip, host_port, container_port):
    """Podman --publish value, keeping the host address of the manifest."""
    if not host_ip:
        return f"{host_port}:{container_port}"
    if ":" in host_ip:
        return f"[{host_ip}]:{host_port}:{container_port}"
    return f"{host_ip}:{host_port}:{container_port}"


def ports_env(ports):
    """MAIL_POD_PORTS value: the --publish specs, comma separated."""
    return ",".join(publish_spec(*item) for item in ports)


def public_port_list(ports):
    """Firewall port list: the host ports not bound to loopback."""
    public = []
    for host_ip, host_port, _ in ports:
        if host_ip in LOOPBACK_HOSTS:
            continue
        entry = f"{host_port}/tcp"
        if entry not in public:
            public.append(entry)
    return public


#
# Turning manifest services into podman run arguments.
#


def volume_spec(entry, env, manifest_dir, volume_dir):
    """Resolve a Compose volume entry for podman run --volume."""
    options = []
    if isinstance(entry, dict):
        source = expand(entry.get("source", ""), env)
        target = expand(entry.get("target", ""), env)
        if entry.get("read_only"):
            options.append("ro")
        selinux = (entry.get("bind") or {}).get("selinux")
        if selinux:
            options.append(selinux)
        volume_type = entry.get("type", "volume")
    else:
        parts = expand(entry, env).split(":")
        source = parts[0] if len(parts) > 0 else ""
        target = parts[1] if len(parts) > 1 else ""
        options = [opt for opt in (parts[2].split(",") if len(parts) > 2 and parts[2] else []) if opt]
        volume_type = "bind" if source.startswith(("/", ".")) else "volume"

    if volume_type == "bind" or source.startswith(("/", ".")):
        if not os.path.isabs(source):
            source = os.path.normpath(os.path.join(manifest_dir, source))
        host = resolve_data_path(source, volume_dir)
        if is_within(host, volume_dir) and not os.path.exists(host):
            # Docker creates a missing bind source; do the same for the module
            # data, never for a host directory outside it.
            os.makedirs(host, exist_ok=True)
        if not is_within(host, volume_dir):
            # Never relabel a directory shared with the rest of the host, such
            # as /etc/letsencrypt: keep read-only, drop :z/:Z.
            options = [opt for opt in options if opt not in ("z", "Z")]
        source = host
    else:
        # Named volume: prefix it so it cannot collide with the module volumes.
        source = "openship-mail-" + source

    spec = [source, target]
    if options:
        spec.append(",".join(options))
    return ":".join(part for part in spec if part)


def service_args(service_name, service, context):
    """podman run arguments for one manifest service."""
    env = context["env"]
    volume_dir = context["volume_dir"]
    manifest_dir = context["manifest_dir"]
    container = expand(service.get("container_name") or f"openship-mail-{service_name}", env)
    args = [
        "podman", "run", "-d", "--replace",
        "--pod-id-file", context["pod_id_file"],
        "--name", container,
        "--label", f"io.openship.mail.service={service_name}",
    ]

    # The pod owns the UTS and network namespaces: per-container hostname and
    # host networking cannot be applied and are not needed (the engine derives
    # its host name from FIRST_DOMAIN).
    if service.get("hostname"):
        log(f"Ignoring hostname of the '{service_name}' service: the pod shares one host name")
    if service.get("network_mode"):
        log(f"Ignoring network_mode of the '{service_name}' service: the pod owns the network")

    for capability in as_list(service.get("cap_add")):
        args += ["--cap-add", str(capability)]
    if service.get("privileged"):
        args.append("--privileged")
    if service.get("user"):
        args += ["--user", expand(service["user"], env)]
    if service.get("working_dir"):
        args += ["--workdir", expand(service["working_dir"], env)]
    if service.get("read_only"):
        args.append("--read-only")
    for entry in as_list(service.get("tmpfs")):
        args += ["--tmpfs", expand(entry, env)]
    for entry in as_list(service.get("security_opt")):
        args += ["--security-opt", expand(entry, env)]

    for env_file in env_file_paths(service):
        path = expand(env_file, env)
        if not os.path.isabs(path):
            path = os.path.normpath(os.path.join(manifest_dir, path))
        resolved = resolve_data_path(path, volume_dir, must_exist=True)
        if resolved is None:
            raise ManifestError(
                "mail_manifest_invalid",
                f"The env file {env_file} of the '{service_name}' service does not exist",
            )
        args += ["--env-file", resolved]
    for key, value in environment_items(service, env):
        args += ["--env", f"{key}={value}"]
    for key, value in context["overrides"].get(service_name, []):
        args += ["--env", f"{key}={value}"]

    for entry in as_list(service.get("volumes")):
        args += ["--volume", volume_spec(entry, env, manifest_dir, volume_dir)]

    entrypoint = command_list(service.get("entrypoint"), env)
    if entrypoint:
        # Podman expects the entrypoint as one string; JSON keeps the argv.
        args += ["--entrypoint", json.dumps(entrypoint)]

    args.append(expand(service["image"], env))
    command = command_list(service.get("command"), env)
    if command:
        args += command
    return container, args


def container_running(name, timeout=15):
    """True once the container runs; a container that exited is a failure."""
    import time

    deadline = time.monotonic() + timeout
    while True:
        proc = subprocess.run(
            ["podman", "container", "inspect", "--format", "{{.State.Running}}", name],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip() == "true":
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def log_ports(service_name, service, env):
    ports = [expand(entry, env) for entry in as_list(service.get("ports"))]
    if ports:
        log(
            f"The '{service_name}' mail service declares ports {', '.join(ports)}: "
            "the pod publishes them while the mail integration is enabled"
        )


def read_container_names(state_dir):
    path = os.path.join(state_dir, "mail", "containers.json")
    try:
        with open(path, encoding="utf-8") as fp:
            names = json.load(fp)
    except (OSError, ValueError):
        return []
    return [str(name) for name in names if name]


def write_container_names(state_dir, names):
    mail_dir = os.path.join(state_dir, "mail")
    os.makedirs(mail_dir, exist_ok=True)
    path = os.path.join(mail_dir, "containers.json")
    temporary = f"{path}.tmp-{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as fp:
        json.dump(names, fp)
    os.replace(temporary, path)


def stop_containers(names):
    # Reverse order: the engine before its database.
    for name in reversed(names):
        subprocess.run(["podman", "stop", "--ignore", "-t", "30", name], check=False)
        subprocess.run(["podman", "rm", "--ignore", "-f", name], check=False)


#
# Actions.
#


def resolve_manifest_path(configured, volume_dir):
    configured = (configured or "").strip() or DEFAULT_MANIFEST_PATH
    if not os.path.isabs(configured):
        raise ManifestError(
            "invalid_manifest_path", f"The mail manifest path must be absolute: {configured}"
        )
    resolved = resolve_data_path(configured, volume_dir, must_exist=True)
    if resolved is None or not os.path.isfile(resolved):
        raise ManifestError(
            "mail_manifest_missing",
            f"No mail manifest at {configured}: run OpenShip's mail setup first, "
            "or set the path to the compose.yaml it wrote",
        )
    return resolved


def manifest_available(configured_path):
    """True when the configured manifest can be found and read."""
    try:
        resolve_manifest_path(configured_path, state_volume_dir())
    except ManifestError:
        return False
    return True


def validate(configured_path, volume_dir=None):
    """Check the manifest and everything the services read. Returns (path, manifest)."""
    volume_dir = volume_dir or state_volume_dir()
    manifest_path = resolve_manifest_path(configured_path, volume_dir)
    manifest = load_manifest(manifest_path)
    env = manifest_env(manifest, manifest_path)
    for service_name in MAIL_SERVICES:
        service = manifest["services"][service_name]
        if not expand(service["image"], env).strip():
            raise ManifestError(
                "mail_manifest_invalid",
                f"Cannot resolve the image of the '{service_name}' mail service",
            )
        for env_file in env_file_paths(service):
            path = expand(env_file, env)
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(os.path.dirname(manifest_path), path))
            if resolve_data_path(path, volume_dir, must_exist=True) is None:
                raise ManifestError(
                    "mail_manifest_invalid",
                    f"The env file {env_file} of the '{service_name}' mail service does not exist",
                )
    return manifest_path, manifest


def start():
    """Start the db and mail services of the manifest in the pod."""
    configured = os.environ.get("MAIL_MANIFEST_PATH", "")
    volume_dir = state_volume_dir()
    manifest_path, manifest = validate(configured, volume_dir)
    env = manifest_env(manifest, manifest_path)
    runtime_dir = os.environ["XDG_RUNTIME_DIR"]
    pod_id_file = os.path.join(runtime_dir, "openship.pod-id")
    if not os.path.exists(pod_id_file):
        raise ManifestError("mail_pod_missing", "The OpenShip pod is not running")

    db_service = manifest["services"]["db"]
    db_port = pod_db_port(db_service)
    if db_port != manifest_db_port(db_service):
        log(
            f"The pod already runs PostgreSQL on {DEFAULT_DB_PORT}: "
            f"the mail database listens on {db_port} instead"
        )
    context = {
        "env": env,
        "volume_dir": volume_dir,
        "manifest_dir": os.path.dirname(manifest_path),
        "pod_id_file": pod_id_file,
        "overrides": {
            "db": [("PGPORT", str(db_port))],
            "mail": [
                ("OPENSHIP_MAIL_DB_HOST", "127.0.0.1"),
                ("OPENSHIP_MAIL_DB_PORT", str(db_port)),
            ],
        },
    }

    names = []
    try:
        for service_name in MAIL_SERVICES:
            service = manifest["services"][service_name]
            log_ports(service_name, service, env)
            container, args = service_args(service_name, service, context)
            log(f"Starting the '{service_name}' mail service as {container}")
            subprocess.run(args, check=True)
            if not container_running(container):
                raise ManifestError(
                    "mail_service_failed",
                    f"The '{service_name}' mail container exited right after start: "
                    "check its image and configuration",
                )
            names.append(container)
    except Exception:
        stop_containers(names)
        raise
    write_container_names(os.environ["AGENT_STATE_DIR"], names)


def stop():
    """Stop and remove the mail containers started from the manifest."""
    names = read_container_names(os.environ["AGENT_STATE_DIR"])
    stop_containers(names)
    try:
        os.unlink(os.path.join(os.environ["AGENT_STATE_DIR"], "mail", "containers.json"))
    except OSError:
        pass


#
# Backup: the manifest volumes under the module home go to state-include.conf,
# anything else is the administrator's responsibility.
#


def update_state_include(paths):
    install_dir = os.environ["AGENT_INSTALL_DIR"]
    config = os.path.join(install_dir, "etc", "state-include.conf")
    try:
        with open(config, encoding="utf-8") as fp:
            original = fp.read()
    except OSError as exc:
        log(f"Cannot read {config}: {exc}")
        return

    lines = []
    skipping = False
    for line in original.splitlines():
        if line.strip() == BACKUP_BEGIN:
            skipping = True
            continue
        if line.strip() == BACKUP_END:
            skipping = False
            continue
        if not skipping:
            lines.append(line)

    if paths:
        lines += ["", BACKUP_BEGIN]
        lines += sorted(set(paths))
        lines.append(BACKUP_END)
    updated = "\n".join(lines).rstrip("\n") + "\n"
    if updated == original:
        return
    temporary = f"{config}.tmp-{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as fp:
        fp.write(updated)
    os.replace(temporary, config)
    log(f"Updated {config} with the mail backup paths" if paths else f"Removed the mail paths from {config}")


def configure_backup(manifest, manifest_path, enabled):
    """Keep the manifest data under the module home in the NS8 backup."""
    include = []
    external = []
    if enabled:
        volume_dir = state_volume_dir()
        env = manifest_env(manifest, manifest_path)
        manifest_dir = os.path.dirname(manifest_path)
        for service in manifest["services"].values():
            for entry in as_list(service.get("volumes")):
                spec = volume_spec(entry, env, manifest_dir, volume_dir)
                source = spec.split(":", 1)[0]
                if not os.path.isabs(source):
                    continue
                if not is_within(source, volume_dir):
                    external.append(source)
                    continue
                if not os.path.exists(source):
                    os.makedirs(source, exist_ok=True)
                relative = os.path.relpath(source, volume_dir)
                top = relative.split(os.sep, 1)[0]
                include.append(os.path.join("volumes", DATA_VOLUME, top))

    update_state_include(include)

    external_file = os.path.join(os.environ["AGENT_STATE_DIR"], "mail", "external-mounts")
    if external:
        os.makedirs(os.path.dirname(external_file), exist_ok=True)
        with open(external_file, "w", encoding="utf-8") as fp:
            fp.write("\n".join(sorted(set(external))) + "\n")
        log(
            "These mail paths are outside the module home and are not backed up "
            "by NS8: " + ", ".join(sorted(set(external)))
        )
    else:
        try:
            os.unlink(external_file)
        except OSError:
            pass
