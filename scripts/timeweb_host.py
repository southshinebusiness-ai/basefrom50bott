"""Transactional Timeweb release. Run independently of SSH via systemd-run."""
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

APP = Path("/opt/basefrom50-stage")
DB = Path("/opt/bot/data/bot.db")
PYTHON = "/opt/bot/venv/bin/python3"
UNIT = "basefrom50bot.service"
BACKUPS = Path("/root/basefrom50-backups")
RUN = Path(__file__).resolve().parent
CURRENT = RUN.parent / "current.json"
PROTECTED = (APP / ".env", Path("/etc/hosts"), Path("/etc/systemd/system") / UNIT)
ALLOWED = re.compile(
    r"main\.py|config\.py|requirements\.txt|(?:handlers|db|utils|content)/[\w/]+\.py|"
    r"content/images/[\w-]+\.(?:png|jpg|jpeg)|content/pdfs/[\w-]+\.pdf|"
    r"content/pdfs/basefrom50_free_guide_parts/part_\d+\.b64"
)


def need(condition):
    if not condition:
        raise RuntimeError("release invariant failed")


def progress(message):
    with (RUN / "status").open("a") as out:
        print(message, file=out, flush=True)


def call(*args, cwd=APP, timeout=40):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, cwd=cwd,
                                   text=True, timeout=timeout).strip()


def blob(path):
    data = path.read_bytes()
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def validate(files):
    need({"requirements.txt", "main.py", "config.py", "handlers/guide.py"} <= set(files))
    for rel, sha in files.items():
        dest = APP / rel
        need(ALLOWED.fullmatch(rel) and dest.resolve() == dest and dest.parent.is_dir())
        need(re.fullmatch(r"[a-f0-9]{40}", sha))


def compare(root, files):
    for rel, sha in files.items():
        path = root / rel
        need(path.is_file() and not path.is_symlink() and blob(path) == sha)
    for pattern in ("*.py", "db/**/*.py", "content/**/*.py", "handlers/**/*.py", "utils/**/*.py"):
        need(all(str(p.relative_to(root)) in files for p in root.glob(pattern)))


def snapshot(dest):
    need(DB.is_file() and DB.resolve() == DB and (APP / "data/bot.db").resolve() == DB)
    with sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True) as src, sqlite3.connect(dest) as saved:
        src.backup(saved)
        need(saved.execute("pragma integrity_check").fetchall() == [("ok",)])
    dest.chmod(0o600)


def preserved(before, after):
    with sqlite3.connect(after.as_uri() + "?mode=ro", uri=True) as c:
        c.execute("ATTACH DATABASE ? AS old", (before.as_uri() + "?mode=ro",))
        for table, fields in (
            ("users", "user_id"),
            ("users where purchased_guide=1", "user_id"),
            ("payments", "id,user_id,label,amount,product"),
            ("payments where status in ('success','completed')", "id,operation_id"),
            ("events", "id,user_id,event_type,created_at,data"),
            ("settings", "key"),
            ("settings where key not glob 'last_label_*'", "key,value"),
        ):
            query = f"select {fields} from old.{table} except select {fields} from main.{table} limit 1"
            need(c.execute(query).fetchone() is None)


def backup(folder, files):
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    need(not BACKUPS.is_symlink() and shutil.disk_usage(BACKUPS).free > 4 * DB.stat().st_size + 300_000_000)
    folder.mkdir(mode=0o700)
    snapshot(folder / "bot.db")
    shutil.copytree(APP, folder / "app", symlinks=True, ignore=shutil.ignore_patterns(
        "data", ".git", ".venv", "venv", "__pycache__", "*.log"))
    compare(folder / "app", files)
    need((folder / "app/.env").read_bytes() == (APP / ".env").read_bytes())
    for path in PROTECTED[1:]:
        shutil.copy2(path, folder / path.name)
    for path in DB.parent.iterdir():
        if path.is_file() and not path.name.startswith("bot.db"):
            (folder / "data").mkdir(exist_ok=True)
            shutil.copy2(path, folder / "data" / path.name)
    (folder / "files.json").write_text(json.dumps(files, sort_keys=True))
    progress("BACKUP " + folder.name)


def install(source, dest):
    # Stage on the same filesystem and publish only complete files.
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            with source.open("rb") as src:
                shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
            if dest.exists():
                st = dest.stat()
                os.fchmod(out.fileno(), st.st_mode & 0o777)
                os.fchown(out.fileno(), st.st_uid, st.st_gid)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)


def active(*, starting=False):
    props = call("systemctl", "show", UNIT, "--property=MainPID,NRestarts,InvocationID,ActiveState,WorkingDirectory")
    values = dict(line.split("=", 1) for line in props.splitlines())
    pid = int(values["MainPID"])
    need(pid > 0 and values["ActiveState"] == "active" and values["WorkingDirectory"] == str(APP))
    cwd = Path(f"/proc/{pid}/cwd")
    # Type=simple can return from systemctl start before the child has
    # entered WorkingDirectory. Wait only for this PID, only at startup.
    if starting:
        for _ in range(50):
            if cwd.resolve() == APP:
                break
            time.sleep(0.1)
    need(cwd.resolve() == APP)
    return pid, values["NRestarts"], values["InvocationID"]


def health():
    with urlopen("http://127.0.0.1:8080/health", timeout=4) as response:
        need(response.status == 200 and response.read(16).strip() == b"ok")


def running():
    expected = active(starting=True)
    for _ in range(20):
        time.sleep(2)
        need(active() == expected)
        logs = call("journalctl", "_SYSTEMD_INVOCATION_ID=" + expected[2], "-n", "200",
                    "--no-pager", "-o", "cat")
        if "Polling started" in logs and "Run polling for bot @basefrom50bot" in logs:
            health()
            break
    else:
        raise RuntimeError("polling not seen")
    time.sleep(12)
    need(active() == expected)
    recent = call("journalctl", "_SYSTEMD_INVOCATION_ID=" + expected[2], "-n", "100",
                  "--no-pager", "-o", "cat")
    need(not re.search("Telegram(Network|Conflict|Unauthorized)Error|OperationalError|Traceback", recent))
    health()
    progress("POLLING_STABLE")
    return expected


def check_runtime(root, db):
    result = call(PYTHON, "-B", str(RUN / "check_runtime.py"), str(db), cwd=root, timeout=55)
    need(result.endswith("BUNDLE_OK"))
    progress("TELEGRAM_IPV4_RIGHTS_PDF_CHECKOUT_STATS_OK")


def confirm():
    progress("READY")
    for _ in range(100):
        if (RUN / "confirm").is_file():
            return
        if (RUN / "abort").is_file():
            break
        time.sleep(1)
    raise RuntimeError("external health check not confirmed")


def switch(changed, old, target, folder, check):
    try:
        call("systemctl", "stop", UNIT)
        for rel in changed:
            install(RUN / "candidate" / rel, APP / rel)
        compare(APP, target)
        call("systemctl", "start", UNIT)
        check(running())
        install(RUN / "target.json", CURRENT)
    except BaseException:
        progress("ROLLBACK_STARTED")
        call("systemctl", "stop", UNIT)
        for rel in changed:
            if rel in old:
                install(folder / "app" / rel, APP / rel)
            else:
                (APP / rel).unlink(missing_ok=True)
        compare(APP, old)
        call("systemctl", "start", UNIT)
        running()
        progress("ROLLBACK_OK")
        raise


def release():
    progress("PREFLIGHT")
    desired = json.loads((RUN / "target.json").read_text())
    target = desired["files"]
    revision = desired["revision"]
    need(re.fullmatch("[a-f0-9]{40}", revision))
    current = json.loads((CURRENT if CURRENT.exists() else RUN / "initial.json").read_text())
    old = current["files"]
    validate(old)
    validate(target)
    need(old.keys() <= target.keys() and old["requirements.txt"] == target["requirements.txt"])
    compare(APP, old)
    changed = sorted(k for k in target if target[k] != old.get(k))
    need(all(k in old or not (APP / k).exists() for k in changed))
    protected = {p: p.read_bytes() for p in PROTECTED}
    need((APP / "data").is_symlink() and (APP / "data").resolve() == DB.parent)
    initial_pid = active()
    health()
    progress(f"FILES {len(old)} TARGET {len(target)} CHANGED {len(changed)}")
    if not changed:
        snapshot(RUN / "check.db")
        try:
            check_runtime(APP, RUN / "check.db")
        finally:
            (RUN / "check.db").unlink(missing_ok=True)
        confirm()
        health()
        need(active() == initial_pid)
        if sys.argv[1] == "deploy":
            install(RUN / "target.json", CURRENT)
        return
    need(sys.argv[1] == "deploy")
    when = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder = BACKUPS / ("release-" + when + "-" + revision[:10])
    backup(folder, old)
    candidate = RUN / "candidate"
    candidate.mkdir()
    for rel in target:
        path = candidate / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        source = (RUN / "payload" if rel in changed else APP) / rel
        need(source.is_file() and not source.is_symlink())
        shutil.copyfile(source, path)
        if rel.endswith(".py"):
            compile(path.read_bytes(), rel, "exec")
    compare(candidate, target)
    (candidate / ".env").symlink_to(APP / ".env")
    (candidate / "data").symlink_to(DB.parent)
    check_runtime(candidate, folder / "bot.db")
    compare(APP, old)
    need(active() == initial_pid and all(p.read_bytes() == v for p, v in protected.items()))

    def check(pid):
        need(pid != initial_pid)
        check_runtime(APP, folder / "bot.db")
        compare(APP, target)
        confirm()
        after = RUN / "after.db"
        try:
            snapshot(after)
            preserved(folder / "bot.db", after)
            check_runtime(APP, after)
        finally:
            after.unlink(missing_ok=True)
        need(all(p.read_bytes() == v for p, v in protected.items()))
        health()
        need(active() == pid)
        progress("DATA_SETTINGS_ENV_HOSTS_VERIFIED")

    switch(changed, old, target, folder, check)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        with (RUN.parent / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release()
            progress("SUCCESS")
    except BaseException as error:
        import traceback
        lines = [str(f.lineno) for f in traceback.extract_tb(error.__traceback__) if f.filename == __file__]
        progress("FAILED " + type(error).__name__ + " " + " ".join(lines))
        raise SystemExit(1)
    finally:
        shutil.rmtree(RUN / "candidate", ignore_errors=True)
        shutil.rmtree(RUN / "payload", ignore_errors=True)
