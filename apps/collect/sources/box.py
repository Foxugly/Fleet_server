"""Box collector: reads the host's own state as an unprivileged user (Linux only)."""

import json
import logging
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from apps.collect.sources.http import SourceError

REBOOT_REQUIRED = Path("/var/run/reboot-required")
REBOOT_PKGS = Path("/var/run/reboot-required.pkgs")
MEMINFO = Path("/proc/meminfo")
# Written by root's fleet-needrestart.timer (foxugly-ops tools/needrestart/) with
# `needrestart -b -r l`: finding the processes that still map replaced libraries needs
# root, reading this file does not.
NEEDRESTART = Path("/var/lib/fleet-box/needrestart")
# Written by root after each weekly pg_dump -> S3 run (key=value lines, `result` is
# systemd's $SERVICE_RESULT) and by root's daily DLM snapshot check (JSON). Root reads
# AWS, Fleet only reads these files: no AWS credential here.
DB_BACKUP = Path("/var/lib/fleet-box/db-backup")
SNAPSHOTS = Path("/var/lib/fleet-box/snapshots")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:/\-]{1,64}$")
SNAP_ID_RE = re.compile(r"^snap-[0-9a-f]{8,32}$")
ERROR_MAX = 200
SERVICE_RE = re.compile(r"^[A-Za-z0-9@._:\-]{1,128}$")
# NEEDRESTART-KSTA: 0 unknown, 1 running kernel is the newest, 2 ABI-compatible upgrade
# pending, 3 version upgrade pending.
KERNEL_STATES = {"1": "current", "2": "pending", "3": "pending"}
TIMEOUT = 60

log = logging.getLogger(__name__)


def parse_apt_upgradable(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("Listing") or "/" not in line:
            continue
        head, _, rest = line.partition(" ")
        package, _, origin = head.partition("/")
        fields = rest.split()
        if not package or not fields:
            continue
        item = {
            "package": package,
            "version": fields[0],
            "origin": origin,
            "security": "-security" in origin,
        }
        if "from:" in rest:
            item["from_version"] = rest.split("from:", 1)[1].strip(" ]")
        out.append(item)
    return out


def parse_failed_units(text: str) -> list[str]:
    return [ln.split()[0] for ln in text.splitlines() if ln.strip()]


def parse_needrestart(text: str) -> dict:
    """`needrestart -b` output: services to restart (checked names), kernel state."""
    services: list[str] = []
    kernel = "unknown"
    for line in text.splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        if key == "NEEDRESTART-SVC" and SERVICE_RE.match(value):
            if value not in services:
                services.append(value)
        elif key == "NEEDRESTART-KSTA":
            kernel = KERNEL_STATES.get(value, "unknown")
    return {"services": services, "kernel": kernel}


def read_needrestart() -> dict | None:
    """None when the root timer never wrote the file (not installed on this host)."""
    try:
        text = NEEDRESTART.read_text(encoding="utf-8", errors="replace")
        mtime = NEEDRESTART.stat().st_mtime
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SourceError(f"needrestart file unreadable: {type(exc).__name__}") from exc
    checked_at = datetime.fromtimestamp(mtime, UTC).isoformat()
    return {**parse_needrestart(text), "checked_at": checked_at}


def _utc_iso(value: object, what: str) -> str:
    """An aware ISO-8601 timestamp, normalised to UTC; anything else is garbled."""
    if not isinstance(value, str):
        raise SourceError(f"{what}: bad timestamp")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise SourceError(f"{what}: bad timestamp") from exc
    if stamp.tzinfo is None:
        raise SourceError(f"{what}: bad timestamp")
    return stamp.astimezone(UTC).isoformat()


def _token(value: object, what: str, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not TOKEN_RE.match(value):
        raise SourceError(f"{what}: bad value")
    return value


def parse_db_backup(text: str) -> dict:
    """Result of the last weekly dump run: result, exit, finished (UTC ISO)."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    exit_ = fields.get("exit", "")
    return {
        "result": _token(fields.get("result"), "db-backup result"),
        # Shown only: an odd value is dropped, not fatal.
        "exit": exit_ if TOKEN_RE.match(exit_) else "",
        "finished": _utc_iso(fields.get("finished"), "db-backup finished"),
    }


def _clean_text(value: object) -> str:
    """Free text written by the checker (AWS messages): printable, capped."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SourceError("snapshots: bad text field")
    text = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(text.split())[:ERROR_MAX]


def parse_snapshots(text: str) -> dict:
    """The daily DLM check: policy state, latest automatic snapshot, or an error."""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise SourceError("snapshots: not JSON") from exc
    if not isinstance(raw, dict):
        raise SourceError("snapshots: not an object")
    latest = raw.get("latest")
    if latest is not None:
        if not isinstance(latest, dict):
            raise SourceError("snapshots: bad latest")
        snap_id = latest.get("id")
        if not isinstance(snap_id, str) or not SNAP_ID_RE.match(snap_id):
            snap_id = ""  # shown only: an odd id is dropped, not fatal
        latest = {
            "id": snap_id,
            "state": _token(latest.get("state"), "snapshots latest state"),
            "start_time": _utc_iso(latest.get("start_time"), "snapshots start_time"),
        }
    count = raw.get("count", 0)
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise SourceError("snapshots: bad count")
    return {
        "checked_at": _utc_iso(raw.get("checked_at"), "snapshots checked_at"),
        "error": _clean_text(raw.get("error")),
        "policy_state": _token(
            raw.get("policy_state"), "snapshots policy_state", required=False
        ),
        "policy_status": _clean_text(raw.get("policy_status")),
        "latest": latest,
        "count": count,
    }


def _read_optional(path: Path, what: str) -> str | None:
    """None when the root timer has not written the file yet."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SourceError(f"{what} file unreadable: {type(exc).__name__}") from exc


def read_backups() -> dict:
    db = _read_optional(DB_BACKUP, "db-backup")
    snaps = _read_optional(SNAPSHOTS, "snapshots")
    return {
        "db_dumps": parse_db_backup(db) if db is not None else None,
        "snapshots": parse_snapshots(snaps) if snaps is not None else None,
    }


def parse_df(text: str) -> dict:
    lines = [ln.split() for ln in text.splitlines() if ln.strip()]
    for cols in lines[1:]:
        if len(cols) >= 6 and cols[-1] == "/":
            return {"mount": "/", "used_pct": int(cols[-2].rstrip("%"))}
    raise SourceError("df output has no / row")


def parse_meminfo(text: str) -> dict:
    kb = {}
    for line in text.splitlines():
        key, _, val = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            kb[key] = int(val.split()[0])
    if len(kb) != 2:
        raise SourceError("meminfo missing MemTotal/MemAvailable")
    return {
        "total_mb": kb["MemTotal"] // 1024,
        "available_mb": kb["MemAvailable"] // 1024,
    }


def _run(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(
            cmd,
            timeout=TIMEOUT,
            check=False,
            capture_output=True,
            text=True,
            # Minimal env: no token or DB password is inherited by the child.
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceError(f"{cmd[0]} failed: {type(exc).__name__}") from exc
    if proc.returncode != 0:
        # stderr goes to the log, never into the stored (API-visible) error.
        log.warning(
            "%s exited %s: %s", cmd[0], proc.returncode, (proc.stderr or "")[:500]
        )
        raise SourceError(f"{cmd[0]} exited {proc.returncode}")
    return proc.stdout


def collect_box() -> dict:
    if not sys.platform.startswith("linux"):
        raise SourceError("box collection only runs on Linux")
    reboot_pkgs = []
    if REBOOT_PKGS.exists():
        reboot_pkgs = [
            ln.strip() for ln in REBOOT_PKGS.read_text().splitlines() if ln.strip()
        ]
    return {
        "apt": parse_apt_upgradable(_run(["apt", "list", "--upgradable"])),
        "reboot_required": REBOOT_REQUIRED.exists(),
        "reboot_pkgs": reboot_pkgs,
        "failed_units": parse_failed_units(
            _run(["systemctl", "--failed", "--no-legend", "--plain"])
        ),
        "disk": parse_df(_run(["df", "-P", "/"])),
        "memory": parse_meminfo(MEMINFO.read_text()),
        "needrestart": read_needrestart(),
        "backups": read_backups(),
    }
