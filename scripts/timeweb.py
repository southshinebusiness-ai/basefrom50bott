"""Publish a tested main commit. All backup data and app secrets stay on Timeweb."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import time

import paramiko

from public_webhook_smoke import check_routes
from timeweb_host import ALLOWED, blob

HOST = "5.129.247.209"
HOST_KEY = "IvZC5ONQ0G6HtVH3efNl7B7VLEjpDujQEYn2iBrNJKI"
ROOT = "/root/basefrom50-deploy"
REPO = "southshinebusiness-ai/basefrom50bott"


def require(ok):
    if not ok:
        raise RuntimeError("Deployment guard failed")


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def require_head(revision):
    require(os.environ["GITHUB_REPOSITORY"] == REPO)
    require(os.environ["GITHUB_REF"] == "refs/heads/main")
    require(git("rev-parse", "HEAD") == revision)
    head = git("ls-remote", "--exit-code", "https://github.com/" + REPO + ".git", "refs/heads/main")
    require(head.split()[0] == revision)


def manifest():
    files = {}
    for entry in git("ls-files", "-s").splitlines():
        attrs, rel = entry.split("\t", 1)
        if not ALLOWED.fullmatch(rel):
            if (rel.startswith(("db/", "handlers/", "utils/", "content/")) and not rel.endswith("/.gitkeep")
                    or "/" not in rel and rel.endswith(".py")):
                raise RuntimeError("Unexpected application file")
            continue
        mode, digest, stage = attrs.split()
        require(mode == "100644" and stage == "0" and blob(Path(rel)) == digest)
        files[rel] = digest
    return files


def ssh(transport, *args):
    with transport.open_session(timeout=15) as session:
        session.settimeout(30)
        session.exec_command(shlex.join(args))
        require(session.recv_exit_status() == 0)


def monitor(client, folder, revision):
    seen = 0
    deadline = time.monotonic() + 420
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            with client.open(folder + "/status", "rb") as src:
                lines = src.read(8192).decode("ascii").splitlines()
        except FileNotFoundError:
            continue
        for line in lines[seen:]:
            require(re.fullmatch(r"[a-zA-Z0-9_ -]{1,140}", line))
            print(line, flush=True)
            if line == "READY":
                verdict = "abort"
                try:
                    check_routes(HOST)
                    require_head(revision)
                    verdict = "confirm"
                except Exception as exc:
                    print("External check failed:", type(exc).__name__, flush=True)
                with client.open(folder + "/" + verdict, "wx"):
                    pass
            if line.startswith("FAILED"):
                raise RuntimeError("Release did not pass host checks")
            if line == "SUCCESS":
                with client.open(ROOT + "/current.json", "rb") as src:
                    result = json.loads(src.read(65536))
                require(result == {"revision": revision, "files": manifest()})
                print("Verified production revision", revision, flush=True)
                return
        seen = len(lines)
    raise RuntimeError("Host monitoring timeout")


def main(action):
    require(action in ("deploy", "verify"))
    revision = os.environ["GITHUB_SHA"]
    require_head(revision)
    target = manifest()
    check_routes(HOST)
    password = os.environ.pop("TIMEWEB_SSH_PASSWORD", "").strip()
    require(password)
    with paramiko.Transport((HOST, 22)) as transport:
        transport.start_client(timeout=15)
        key = transport.get_remote_server_key().asbytes()
        require(base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip("=") == HOST_KEY)
        transport.auth_password("root", password, fallback=False)
        require(transport.is_authenticated())
        transport.set_keepalive(15)
        nonce = secrets.token_hex(10)
        folder = ROOT + "/" + nonce
        ssh(transport, "install", "-d", "-m", "0700", ROOT, folder, folder + "/payload")
        with paramiko.SFTPClient.from_transport(transport) as client:
            client.get_channel().settimeout(35)

            def put(name, data):
                dest = folder + "/" + name
                client.putfo(io.BytesIO(data), dest, file_size=len(data))
                client.chmod(dest, 0o600)

            initial = Path("scripts/initial-timeweb.json").read_bytes()
            try:
                with client.open(ROOT + "/current.json", "rb") as src:
                    current = json.loads(src.read(65536))
            except FileNotFoundError:
                current = json.loads(initial)
            if action == "verify":
                require(current == {"revision": revision, "files": target})
            put("initial.json", initial)
            put("target.json", json.dumps({"revision": revision, "files": target}).encode())
            for name in ("timeweb_host.py", "check_runtime.py"):
                put(name, Path("scripts", name).read_bytes())
            created = set()
            for rel, digest in target.items():
                if digest == current["files"].get(rel):
                    continue
                parent = folder + "/payload"
                for part in Path(rel).parts[:-1]:
                    parent += "/" + part
                    if parent not in created:
                        client.mkdir(parent, mode=0o700)
                        created.add(parent)
                put("payload/" + rel, Path(rel).read_bytes())
            require_head(revision)
            ssh(transport, "systemd-run", "--quiet", "--collect", "--unit=basefrom50-sync-" + nonce,
                "/usr/bin/python3", "-I", folder + "/timeweb_host.py", action)
            monitor(client, folder, revision)


if __name__ == "__main__":
    main(sys.argv[1])
