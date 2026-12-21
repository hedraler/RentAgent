"""Manage only an isolated local Compose project. Never echo expanded configuration."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV_FILE = ROOT / "runtime" / "compose.env"
STACK_FILE = ROOT / "runtime" / "stack.env"
LOOPBACK = "127.0.0.1"


def project(dev: bool):
    return ("rentagent-check", DEV_FILE) if dev else ("rent-agent", STACK_FILE)


def local_metadata(*args):
    """Read only local Docker metadata. An unavailable engine is not an empty inventory."""
    try:
        result = subprocess.run(
            [*docker_cli(), *args],
            cwd=ROOT,
            env=environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
        return result.stdout.decode("ascii").splitlines()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise SystemExit("Cannot verify local Docker metadata. No changes made.") from None


def create_private_file(name: str, path: Path, port: int):
    # Check both standard names (including unlabelled restores) and Compose ownership.
    volumes = local_metadata("volume", "ls", "--quiet")
    if {f"{name}_mysql", f"{name}_state"}.intersection(volumes) or local_metadata(
        "volume", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={name}"
    ):
        raise SystemExit(f"Existing project volumes found. Restore the original {path.name}.")
    path.parent.mkdir(parents=True, exist_ok=True)
    password = secrets.token_hex(24)
    config = (
        f"RENT_DB_PASSWORD={password}\n"
        f"RENT_DB_ROOT_PASSWORD={secrets.token_hex(32)}\n"
        f"RENT_MYSQL_URL=mysql://rent:{password}@{LOOPBACK}:33318/rent_agent\n"
        f"RENT_REDIS_URL=redis://{LOOPBACK}:36318/0\n"
        f"RENT_PORT={port}\n"
    )
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="utf8", newline="\n") as stream:
            stream.write(config)


def initialize(*, dev: bool, port: int, create: bool):
    name, path = project(dev)
    if not path.exists():
        if not create:
            raise SystemExit(f"Missing {path.name}. Restore it or run init for a new project.")
        create_private_file(name, path, port)
    values = dict(
        line.split("=", 1)
        for line in path.read_text("utf-8-sig").splitlines()
        if line.strip() and "=" in line and not line.startswith("#")
    )
    if not all(
        re.fullmatch(r"[A-Za-z0-9_-]{16,128}", values.get(key, ""))
        for key in ("RENT_DB_PASSWORD", "RENT_DB_ROOT_PASSWORD")
    ):
        raise SystemExit(
            "Invalid database configuration. Restore the existing private environment file."
        )
    try:
        configured = int(values.get("RENT_PORT", port))
    except ValueError:
        raise SystemExit("Incorrect HTTP port in the environment file.") from None
    if not 1024 <= configured <= 65535:
        raise SystemExit("Incorrect HTTP port in the environment file.")
    return configured


def docker_cli():
    # Local Docker Desktop or the local Linux socket. Ignore remote CLI contexts.
    endpoint = (
        "npipe:////./pipe/dockerDesktopLinuxEngine"
        if os.name == "nt"
        else "unix:///var/run/docker.sock"
    )
    return ["docker", "--host", endpoint]


def command(*, check=False):
    name, env = project(check)
    args = [
        *docker_cli(),
        "compose",
        "--env-file",
        str(env),
        "-p",
        name,
        "-f",
        "compose.yaml",
    ]
    if check:
        args.extend(["-f", "deploy/compose.dev.yaml"])
    return args


def environment(**overrides):
    # Compose resolves process variables before --env-file. Do not silently point
    # an existing volume at credentials from the user's interactive shell.
    skip = ("RENT_", "DOCKER_HOST", "DOCKER_CONTEXT", "COMPOSE_", "DASHSCOPE_", "LANGFUSE_")
    return {**{k: v for k, v in os.environ.items() if not k.startswith(skip)}, **overrides}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "action", choices=["init", "up", "db", "stop", "status", "check", "rebuild", "rollback"]
    )
    ap.add_argument(
        "--dev", action="store_true", help="Isolated test stack with loopback-only database ports"
    )
    ap.add_argument(
        "--port", type=int, help="First initialization only. Defaults to 8018 or 18028 in test mode"
    )
    ap.add_argument("--tag", help="Local app image tag (default dev, required for rollback)")
    ap.add_argument("--api-id", help="Expected full local API image ID for rollback")
    ap.add_argument("--web-id", help="Expected full local Web image ID for rollback")
    ap.add_argument("--no-rerank", action="store_true", help="Use RRF directly")
    args = ap.parse_args(argv)
    if args.tag is not None and not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,60}", args.tag):
        ap.error("Invalid local image tag")
    if args.port is not None and not 1024 <= args.port <= 65535:
        ap.error("Invalid local HTTP port")
    if args.action == "db" and not args.dev:
        ap.error("Pass --dev to publish loopback database ports.")
    expected = {"api": args.api_id, "web": args.web_id}
    if args.action == "rollback":
        if not args.tag or not all(
            re.fullmatch(r"sha256:[a-f0-9]{64}", value or "") for value in expected.values()
        ):
            ap.error("Rollback requires --tag, --api-id and --web-id with full sha256 IDs.")
    elif any(value is not None for value in expected.values()):
        ap.error("Image ID checks require the rollback action.")
    port = initialize(
        dev=args.dev,
        port=args.port or (18028 if args.dev else 8018),
        create=args.action in ("init", "up", "db", "rebuild"),
    )
    if args.port and args.port != port:
        ap.error("The private environment already defines another port. No file was overwritten.")
    if args.action == "init":
        print("Local settings ready. Keep runtime/ private and backed up.")
        return 0
    if args.action == "rollback":
        for service, image_id in expected.items():
            image = f"rentagent-{service}:{args.tag}"
            if local_metadata("image", "inspect", "--format", "{{.Id}}", image) != [image_id]:
                raise SystemExit(f"Unexpected local {service} image ID. Rollback cancelled.")
    up = ["up", "-d", "--wait", "--wait-timeout", "210"]
    actions = {
        "check": ["config", "--quiet"],
        "up": up,
        "rollback": [*up, "--no-build", "--pull", "never", "--no-deps", "api", "web"],
        "rebuild": ["up", "-d", "--build", "--wait", "--wait-timeout", "300"],
        "db": ["up", "-d", "--wait", "--wait-timeout", "120", "mysql", "redis"],
        "stop": ["stop"],
        "status": ["ps"],
    }
    status = subprocess.run(
        [*command(check=args.dev), *actions[args.action]],
        env=environment(RENT_TAG=args.tag or "dev", RENT_RERANK="0" if args.no_rerank else "1"),
        cwd=ROOT,
        check=False,
    ).returncode
    if status == 0 and args.action in ("up", "rebuild", "rollback"):
        print(f"RentAgent offline demo ready at http://{LOOPBACK}:{port}/")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
