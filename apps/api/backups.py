"""Backup health (« Sauvegardes »): weekly DB dumps and DLM disk snapshots.

The box collector stores what root's timers wrote (`backups` in the box snapshot);
the verdict is computed here, at read time, because it depends on the current time:
a dump that was fine last week turns bad when no new one arrives.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

#: A weekly job: one missed Sunday (plus a day of slack) is bad.
MAX_BACKUP_AGE = timedelta(days=8)
#: The snapshot checker runs daily: two days of silence means it stalled.
MAX_CHECK_AGE = timedelta(days=2)

BACKUP_STATES = ["ok", "warn", "bad"]
#: unknown: file not written yet (or no box snapshot); failed: $SERVICE_RESULT is
#: not success; old: last run older than MAX_BACKUP_AGE.
DB_DUMP_REASONS = ["ok", "unknown", "failed", "old"]
#: error: the checker could not read AWS; policy: DLM policy not ENABLED;
#: no_snapshot: no automatic snapshot at all; snapshot_error: the latest one failed;
#: old: latest older than MAX_BACKUP_AGE; stalled: checker silent > MAX_CHECK_AGE.
SNAPSHOT_REASONS = [
    "ok",
    "unknown",
    "error",
    "policy",
    "no_snapshot",
    "snapshot_error",
    "old",
    "stalled",
]

_EMPTY_DB = {"result": None, "exit": None, "finished": None}
_EMPTY_SNAPSHOTS = {
    "checked_at": None,
    "error": "",
    "policy_state": None,
    "policy_status": None,
    "latest": None,
    "count": None,
}


def _parse(value: Any) -> datetime | None:
    """Stored timestamps are re-checked: a bad one reads as unknown age."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def _older_than(value: Any, limit: timedelta, now: datetime) -> bool:
    stamp = _parse(value)
    return stamp is None or now - stamp > limit


def _db_dumps(data: Any, now: datetime) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"state": "warn", "reason": "unknown", **_EMPTY_DB}
    out = {key: data.get(key) for key in _EMPTY_DB}
    if data.get("result") != "success":
        return {"state": "bad", "reason": "failed", **out}
    if _older_than(data.get("finished"), MAX_BACKUP_AGE, now):
        return {"state": "bad", "reason": "old", **out}
    return {"state": "ok", "reason": "ok", **out}


def _snapshots(data: Any, now: datetime) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"state": "warn", "reason": "unknown", **_EMPTY_SNAPSHOTS}
    out = {key: data.get(key, default) for key, default in _EMPTY_SNAPSHOTS.items()}
    out["error"] = out["error"] or ""
    latest = data.get("latest")
    if not isinstance(latest, dict):
        latest = None
    out["latest"] = latest
    # Worst first: a stalled checker never hides a known failure.
    if out["error"]:
        reason = "error"
    elif data.get("policy_state") != "ENABLED":
        reason = "policy"
    elif latest is None:
        reason = "no_snapshot"
    elif latest.get("state") == "error":
        reason = "snapshot_error"
    elif _older_than(latest.get("start_time"), MAX_BACKUP_AGE, now):
        reason = "old"
    elif _older_than(data.get("checked_at"), MAX_CHECK_AGE, now):
        return {"state": "warn", "reason": "stalled", **out}
    else:
        return {"state": "ok", "reason": "ok", **out}
    return {"state": "bad", "reason": reason, **out}


def backups_health(backups: Any, now: datetime) -> dict[str, Any]:
    """`backups` is the box snapshot's `backups` block (None when unknown)."""
    if not isinstance(backups, dict):
        backups = {}
    db = _db_dumps(backups.get("db_dumps"), now)
    snaps = _snapshots(backups.get("snapshots"), now)
    worst = max(db["state"], snaps["state"], key=BACKUP_STATES.index)
    return {"state": worst, "db_dumps": db, "snapshots": snaps}
