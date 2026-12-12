"""Traffic-light aggregation of collected snapshots. Pure logic, no HTTP."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from apps.collect import store
from apps.collect.intervals import INTERVALS
from apps.collect.sources.github import OK_CONCLUSIONS

STALE_FACTOR = 3
TLS_RED_DAYS = 14
DISK_RED_PCT = 90
HIGH_SEVERITIES = {"critical", "high"}

#: Worst first. `none` only ever wins when there is nothing else to compare.
STATE_ORDER = ["error", "red", "stale", "orange", "green", "none"]


Reason = dict[str, Any]  # {"code": str, "params": {name: int | str}}

#: Reasons whose `n` is the cell's aggregated `count`, not a per-subject number.
COUNT_CODES = {"open_items", "unresolved", "outdated"}


def _reason(code: str, **params: int | str) -> Reason:
    return {"code": code, "params": params}


@dataclass(frozen=True)
class Verdict:
    state: str  # red | orange | green
    count: int
    reasons: tuple[Reason, ...] = ()  # most severe first, empty when green
    #: Information that does not change the colour (e.g. blocked updates).
    notes: tuple[Reason, ...] = ()


def _verdict(
    red: bool,
    count: int,
    reasons: list[Reason] | None = None,
    notes: list[Reason] | None = None,
) -> Verdict:
    found = tuple(reasons or ())
    info = tuple(notes or ())
    if red:
        # A red cell always shows at least one thing to look at.
        return Verdict("red", max(count, 1), found, info)
    return Verdict("orange" if count else "green", count, found, info)


def _health(data: dict[str, Any]) -> Verdict:
    status = data.get("status")
    count = 0 if status == 200 else 1
    days = data.get("tls_days_left")
    # Ruling R5: failed TLS verification/handshake is red.
    tls_error = "TLS " in (data.get("error") or "")
    expiring = days is not None and days < TLS_RED_DAYS
    reasons: list[Reason] = []
    if status is not None and status != 200:
        reasons.append(_reason("http_status", status=status))
    if status is None:
        reasons.append(_reason("unreachable"))
    if tls_error:
        reasons.append(_reason("tls_error"))
    if expiring:
        reasons.append(_reason("tls_expiring", days=days))
    return _verdict(status != 200 or tls_error or expiring, count, reasons)


def _github(data: dict[str, Any]) -> Verdict:
    dependabot = data.get("dependabot_alerts") or []
    code_scanning = data.get("code_scanning") or []
    secrets = data.get("secret_scanning") or []
    main_run = data.get("main_run")
    # Deny by default: any conclusion that is not explicitly OK is a failure.
    main_failed = bool(main_run) and main_run.get("conclusion") not in OK_CONCLUSIONS
    opened = len(data.get("prs") or []) + len(data.get("issues") or [])
    count = (
        opened
        + len(dependabot)
        + len(code_scanning)
        + len(secrets)
        + (1 if main_failed else 0)
    )
    high_alerts = [
        a
        for a in (*dependabot, *code_scanning)
        if (a.get("severity") or "").lower() in HIGH_SEVERITIES
    ]
    reasons: list[Reason] = []
    if main_failed:
        workflow = main_run.get("workflow") or ""
        reasons.append(_reason("main_ci_failed", workflow=workflow))
    if secrets:
        reasons.append(_reason("secret_alert", n=len(secrets)))
    if high_alerts:
        reasons.append(_reason("high_alert", n=len(high_alerts)))
    if count:
        # What the count is made of, so the UI can say "2 PR · 5 code alerts"
        # rather than a bare "7 open". Summed over subjects like `n`.
        reasons.append(
            _reason(
                "open_items",
                n=count,
                prs=len(data.get("prs") or []),
                issues=len(data.get("issues") or []),
                dependabot=len(dependabot),
                code_scanning=len(code_scanning),
                secrets=len(secrets),
                main_ci=1 if main_failed else 0,
            )
        )
    return _verdict(main_failed or bool(secrets) or bool(high_alerts), count, reasons)


def _sentry(data: dict[str, Any]) -> Verdict:
    count = int(data.get("unresolved") or 0)
    return _verdict(False, count, [_reason("unresolved", n=count)] if count else None)


def _hold_of(item: dict[str, Any]) -> dict[str, Any] | None:
    """The declared hold (`kind: hold` blocker) of an outdated item, if any."""
    blockers = item.get("blocked_by")
    if not isinstance(blockers, list):
        return None
    return next(
        (b for b in blockers if isinstance(b, dict) and b.get("kind") == "hold"), None
    )


def _held_note(held: list[dict[str, Any]]) -> Reason:
    """`n` held updates; the first one named, with its file, range and comment."""
    first = held[0]
    hold = _hold_of(first) or {}
    return _reason(
        "held_updates",
        n=len(held),
        package=str(first.get("name") or ""),
        latest=str(first.get("latest") or ""),
        file=str(hold.get("package") or ""),
        range=str(hold.get("range") or ""),
        note=str(hold.get("note") or ""),
    )


def _stoppers(item: dict[str, Any]) -> list[dict[str, Any]]:
    """The blockers that stop an outdated item: all but `cap` ones (a bound
    written without a comment is an update to decide, not a block)."""
    blockers = item.get("blocked_by")
    if not isinstance(blockers, list):
        return []
    return [b for b in blockers if isinstance(b, dict) and b.get("kind") != "cap"]


def _blocked_note(blocked: list[dict[str, Any]]) -> Reason:
    """`n` blocked updates; the first one named, with its first blocker."""
    first = blocked[0]
    by = _stoppers(first)[0]
    return _reason(
        "blocked_updates",
        n=len(blocked),
        package=str(first.get("name") or ""),
        latest=str(first.get("latest") or ""),
        by=str(by.get("package") or ""),
        version=str(by.get("version") or ""),
    )


def _deps(data: dict[str, Any]) -> Verdict:
    # A major bump is orange, never red. An update another installed package holds
    # back, or the project's requirements.in holds on purpose (`blocked_by`), cannot
    # be done yet: it is a note, not a finding. An uncommented cap (`kind: cap`)
    # stops nothing: the item counts, it is an update to decide.
    outdated = data.get("outdated") or []
    stuck = [o for o in outdated if _stoppers(o)]
    held = [o for o in stuck if _hold_of(o) is not None]
    blocked = [o for o in stuck if _hold_of(o) is None]
    count = len(outdated) - len(stuck)
    notes = []
    if blocked:
        notes.append(_blocked_note(blocked))
    if held:
        notes.append(_held_note(held))
    return _verdict(
        False, count, [_reason("outdated", n=count)] if count else None, notes
    )


def _box(data: dict[str, Any]) -> Verdict:
    apt = data.get("apt") or []
    failed = data.get("failed_units") or []
    # Absent (older snapshots, timer not installed) = nothing known to restart.
    needrestart = data.get("needrestart") or {}
    restart = needrestart.get("services") or []
    # A newer kernel waiting to boot is a reboot, reboot-required file or not.
    reboot = bool(data.get("reboot_required")) or needrestart.get("kernel") == "pending"
    used = (data.get("disk") or {}).get("used_pct") or 0
    security = [p for p in apt if p.get("security")]
    red = bool(failed) or bool(security) or used >= DISK_RED_PCT
    count = len(apt) + len(failed) + len(restart) + (1 if reboot else 0)
    reasons: list[Reason] = []
    if failed:
        reasons.append(_reason("failed_units", n=len(failed)))
    if security:
        reasons.append(_reason("security_updates", n=len(security)))
    if used >= DISK_RED_PCT:
        reasons.append(_reason("disk_full", pct=used))
    if len(apt) > len(security):
        reasons.append(_reason("updates", n=len(apt) - len(security)))
    if reboot:
        reasons.append(_reason("reboot_required"))
    if restart:
        reasons.append(_reason("restart_pending", n=len(restart)))
    return _verdict(red, count, reasons)


def _agent(data: dict[str, Any]) -> Verdict:
    # Online or not is shown, never coloured: the PC is off at night.
    agents = data.get("agents") or []
    outdated = [a for a in agents if a.get("up_to_date") is False]
    unknown = [a for a in agents if a.get("up_to_date") is None]
    notes: list[Reason] = []
    if not agents:
        notes.append(_reason("agent_none"))
    if unknown:
        notes.append(_reason("agent_unverified", n=len(unknown)))
    reasons = [_reason("agent_outdated", n=len(outdated))] if outdated else None
    return _verdict(False, len(outdated), reasons, notes)


def _worst(*states: str) -> str:
    return min(states, key=STATE_ORDER.index)


_EVALUATORS = {
    "health": _health,
    "github": _github,
    "sentry": _sentry,
    "deps": _deps,
    "box": _box,
    "agent": _agent,
}


def cell(source: str, subjects: list[str], now: datetime) -> dict[str, Any]:
    """Aggregate the latest snapshots of `subjects` into one dashboard cell."""
    if not subjects:
        return {
            "state": "none",
            "count": 0,
            "collected_at": None,
            "error": "",
            "reason": None,
            "notes": [],
        }

    stale_after = STALE_FACTOR * INTERVALS[source]
    evaluate = _EVALUATORS[source]
    verdicts: list[tuple[str, tuple[Reason, ...]]] = []
    count = 0
    notes: dict[str, Reason] = {}  # by code, `n` summed over the subjects
    #: Integer params of the COUNT_CODES reasons, summed over the subjects.
    totals: dict[str, dict[str, int]] = {}
    ok_times: list[datetime] = []
    error = ""
    error_collected_at: datetime | None = None

    for subject in subjects:
        latest = store.latest(source, subject)
        good = store.latest_ok(source, subject)
        if good is not None:
            ok_times.append(good.collected_at)
            verdict = evaluate(good.data)
            count += verdict.count
            for found in verdict.reasons:
                if found["code"] in COUNT_CODES:
                    sums = totals.setdefault(found["code"], {})
                    for key, value in found["params"].items():
                        if isinstance(value, int) and not isinstance(value, bool):
                            sums[key] = sums.get(key, 0) + value
            for note in verdict.notes:
                _merge_note(notes, note)
        if latest is None:
            verdicts.append(("stale", (_reason("never_collected"),)))
        elif not latest.ok:
            verdicts.append(("error", (_reason("collect_error"),)))
            if not error:
                error = latest.error
                error_collected_at = good.collected_at if good else None
        else:
            verdict = evaluate(latest.data)
            if (now - latest.collected_at).total_seconds() > stale_after:
                # Old data still counts: red stays red, green/orange become stale.
                if _worst(verdict.state, "stale") == "stale":
                    stamp = latest.collected_at.isoformat()
                    verdicts.append(("stale", (_reason("stale", collected_at=stamp),)))
                    continue
            verdicts.append((verdict.state, verdict.reasons))

    # min() keeps the first of equally bad subjects.
    state, reasons = min(verdicts, key=lambda v: STATE_ORDER.index(v[0]))
    if state == "error":
        collected = error_collected_at
    else:
        collected = min(ok_times) if ok_times else None
        error = ""
    top = reasons[0] if reasons and state not in ("green", "none") else None
    if top is not None and top["code"] in COUNT_CODES:
        top = _reason(top["code"], **{**totals.get(top["code"], {}), "n": count})
    if state == "green" and notes:
        # A green cell holding notes says why it is not plainly green.
        top = next(iter(notes.values()))
    return {
        "state": state,
        "count": count,
        "collected_at": collected.isoformat() if collected else None,
        "error": error,
        "reason": top,
        "notes": list(notes.values()),
    }


def _merge_note(notes: dict[str, Reason], note: Reason) -> None:
    seen = notes.get(note["code"])
    if seen is None:
        notes[note["code"]] = _reason(note["code"], **note["params"])
    elif "n" in seen["params"]:
        seen["params"]["n"] += note["params"].get("n", 0)


def worst_rank(cells: dict[str, dict[str, Any]]) -> int:
    return min(STATE_ORDER.index(c["state"]) for c in cells.values())
