"""Transactional code-only releases. Never replaces venv, models, current config or live databases."""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

PARTS = ("carjarvis", "web", "VERSION", "BUILD")
SERVICES = ("jarvis-web", "jarvis-history", "jarvis-nav", "jarvis-obd", "jarvis-brain", "jarvis-listen", "jarvis-stt", "jarvis-tts", "jarvis-player", "jarvis-output")


def copy(source, dest):
    if source.is_dir():
        shutil.copytree(source, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        shutil.copy2(source, dest)


def fingerprints(root):
    result = {}
    for part in PARTS:
        p = root / part
        for f in p.rglob("*") if p.is_dir() else [p]:
            if f.is_symlink():
                raise ValueError("Release source must not contain symbolic links")
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
                result[str(f.relative_to(root))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return result


def affected(changed):
    """Services to restart. Modules import each other (web loads music_library, obd loads headlights,
    brain loads player...), so any Python change restarts every service: a hand-kept map goes stale
    and leaves old code running after a "successful" update. Dashboard-only changes restart the web."""
    result = set()
    for name in changed:
        part = Path(name).parts[0]
        if part == "carjarvis":
            return sorted(SERVICES)
        if part == "web":
            result.add("jarvis-web")
    return sorted(result)


class Manager:
    def __init__(self, app, backups, state=None, config=None, control=None, health=None, settle=None):
        self.app, self.backups = Path(app).resolve(), Path(backups).resolve()
        self.state = Path(state) if state else None
        self.config = Path(config) if config else None
        self.control = control or self.systemctl
        self.health = health or self.check_health
        # systemd says "active" the moment a service starts, so a service that crashes a few
        # seconds later would pass. Healthy means healthy now and again after this many seconds.
        self.settle = settle if settle is not None else (0 if health else 12)
        self.restarts = {}

    @staticmethod
    def systemctl(action, units):
        if units:
            subprocess.run(["systemctl", action, *units], check=True)

    @staticmethod
    def restart_count(unit):
        out = subprocess.run(["systemctl", "show", "-p", "NRestarts", "--value", unit],
                             capture_output=True, text=True).stdout.strip()
        return int(out) if out.isdigit() else 0

    def check_health(self, units):
        for unit in units:
            if subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode:
                return False
            # Restart=always hides a crash loop between restarts; any automatic restart since
            # the update started counts as a failure.
            if self.restart_count(unit) > self.restarts.get(unit, 0):
                return False
        if "jarvis-web" in units:
            port = "80"
            if self.config and self.config.exists():
                for line in self.config.read_text().splitlines():
                    if line.startswith("WEB_PORT="):
                        port = line.partition("=")[2].strip().strip('"')
            try:
                with urllib.request.urlopen("http://127.0.0.1:"+port+"/api/prefs", timeout=3) as response:
                    return response.status == 200
            except urllib.error.HTTPError as e:
                return e.code == 401
            except OSError:
                return False
        return True

    def validate(self, source):
        source = Path(source).resolve()
        for part in ("carjarvis", "web", "VERSION"):
            if (source / part).is_symlink():
                raise ValueError("Release parts must not be symbolic links")
            if not (source / part).exists():
                raise ValueError("Incomplete release: missing "+part)
        if not (source / "web/dash.html").is_file():
            raise ValueError("Missing dashboard")
        fingerprints(source)
        for f in (source / "carjarvis").glob("*.py"):
            compile(f.read_text(encoding="utf-8"), str(f), "exec")
        return source

    def snapshot(self, kind="release"):
        name = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"-"+uuid.uuid4().hex[:6]
        self.backups.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest = self.backups/name
        dest.mkdir(mode=0o700)
        code = dest/"code"
        code.mkdir()
        for part in PARTS:
            if (self.app/part).exists():
                copy(self.app/part, code/part)
        data = dest/"recovery-data"
        data.mkdir(mode=0o700)
        if self.config and self.config.exists():
            shutil.copy2(self.config, data/"jarvis.conf")
        if self.state and self.state.exists():
            for f in self.state.glob("*.json"):
                if f.is_file() and not f.is_symlink():
                    shutil.copy2(f, data/f.name)
            for f in self.state.glob("*.db"):
                if f.is_symlink():
                    continue
                source_db = sqlite3.connect(f.as_uri()+"?mode=ro", uri=True)
                target_db = sqlite3.connect(data/f.name)
                try:
                    source_db.backup(target_db)
                finally:
                    source_db.close(); target_db.close()
        (dest/"release.json").write_text(json.dumps({"created":time.time(), "version":(code/"VERSION").read_text().strip() if (code/"VERSION").exists() else "unknown", "complete":True, "kind":kind}))
        return dest

    def replace(self, source):
        # Prepare all content first; backup is complete before any directory is swapped.
        stage = self.app/(".release-stage-"+uuid.uuid4().hex)
        stage.mkdir()
        try:
            for part in PARTS:
                if (source/part).exists():
                    copy(source/part, stage/part)
            for part in PARTS:
                target, prepared = self.app/part, stage/part
                if not prepared.exists():
                    continue
                previous = stage/(part+".previous")
                if target.exists():
                    target.rename(previous)
                prepared.rename(target)
        finally:
            # Generated stage is always an immediate child of the fixed app root.
            if stage.parent == self.app and stage.name.startswith(".release-stage-"):
                shutil.rmtree(stage)

    def wait_health(self, units, seconds=30):
        if self.health == self.check_health:
            self.restarts = {u: self.restart_count(u) for u in units}
        deadline = time.monotonic()+seconds
        while True:
            if self.health(units):
                if not self.settle:
                    return True
                time.sleep(self.settle)
                if self.health(units):
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(1)

    def install(self, source, health_seconds=30, kind="release"):
        source = self.validate(source)
        before, after = fingerprints(self.app), fingerprints(source)
        changed = sorted(k for k in set(before)|set(after) if before.get(k) != after.get(k))
        if not changed:
            return {"changed":[], "backup":None}
        units = affected(changed)
        backup = self.snapshot(kind)
        try:
            self.control("stop", units)
            self.replace(source)
            self.control("start", units)
            if not self.wait_health(units, health_seconds):
                raise RuntimeError("Release health check failed")
        except Exception as error:
            self.control("stop", units)
            self.replace(backup/"code")
            self.control("start", units)
            if not self.wait_health(units, health_seconds):
                raise RuntimeError("Update failed and recovery needs attention; backup "+str(backup)) from error
            raise RuntimeError("Update failed; previous code restored. Backup "+str(backup)) from error
        self.prune()
        return {"changed":changed, "services":units, "backup":str(backup)}

    def releases(self):
        result = []
        if self.backups.exists():
            for p in self.backups.iterdir():
                if p.is_dir() and not p.is_symlink() and (p/"release.json").is_file():
                    try:
                        info=json.loads((p/"release.json").read_text())
                        if info.get("complete"):
                            result.append({"name":p.name, **info})
                    except (OSError, ValueError):
                        pass
        return sorted(result,key=lambda x:x["created"],reverse=True)

    def rollback(self, name=None, health_seconds=30):
        releases=self.releases()
        if not releases:
            raise ValueError("No release backup exists")
        if not name:
            # The newest snapshot taken before an install, never the copy of the code a previous
            # rollback replaced; otherwise a second rollback would put the broken code back.
            regular = [r for r in releases if r.get("kind", "release") == "release"]
            if not regular:
                raise ValueError("No release backup exists")
            name = regular[0]["name"]
        if name not in {r["name"] for r in releases}:
            raise ValueError("Unknown backup")
        return self.install(self.backups/name/"code", health_seconds, kind="pre-rollback")

    def prune(self):
        # Keep the three newest install snapshots and the newest pre-rollback copy.
        releases = self.releases()
        regular = [r for r in releases if r.get("kind", "release") == "release"]
        other = [r for r in releases if r.get("kind", "release") != "release"]
        for info in regular[3:] + other[1:]:
            p=self.backups/info["name"]
            if p.parent==self.backups and not p.is_symlink():
                shutil.rmtree(p)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check","install","list","rollback","snapshot"))
    parser.add_argument("--source")
    parser.add_argument("--release")
    args=parser.parse_args()
    if os.geteuid()!=0:
        parser.error("Run with sudo")
    manager=Manager("/opt/car-jarvis","/var/backups/car-jarvis/releases","/var/lib/car-jarvis","/etc/car-jarvis/jarvis.conf")
    if args.action=="list":result=manager.releases()
    elif args.action=="snapshot":result={"backup":str(manager.snapshot())}
    elif args.action=="rollback":result=manager.rollback(args.release)
    else:
        if not args.source:parser.error("--source is required")
        source=manager.validate(args.source)
        result={"valid":True} if args.action=="check" else manager.install(source)
    if args.action in ("install","rollback"):
        # Keep the updater's own copy in step with the code it just installed (one source file).
        installed=Path("/opt/car-jarvis/carjarvis/release.py")
        if installed.is_file():
            shutil.copyfile(installed,"/usr/local/lib/car-jarvis-release.py")
    print(json.dumps(result,indent=2))


if __name__=="__main__":
    main()
