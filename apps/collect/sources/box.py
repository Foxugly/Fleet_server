"""Box collector: reads the host's own state as an unprivileged user (Linux only)."""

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
    }
