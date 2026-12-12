"""Backup health (« Sauvegardes »): rules, box endpoint and overview fields."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.api.backups import backups_health
from apps.collect.models import Snapshot

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def ago(**kw: float) -> str:
    return (NOW - timedelta(**kw)).isoformat()


def dumps(**over: Any) -> dict[str, Any]:
    return {"result": "success", "exit": "exited/0", "finished": ago(days=1), **over}


def latest(**over: Any) -> dict[str, Any]:
    return {"id": "snap-1", "state": "completed", "start_time": ago(days=1), **over}


def snaps(**over: Any) -> dict[str, Any]:
    return {
        "checked_at": ago(hours=4),
        "error": "",
        "policy_state": "ENABLED",
        "policy_status": "ENABLED",
        "latest": latest(),
        "count": 4,
        **over,
    }


def health(db: Any = None, sn: Any = None) -> dict[str, Any]:
    return backups_health({"db_dumps": db, "snapshots": sn}, NOW)


def states(result: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        result["state"],
        result["db_dumps"]["state"],
        result["db_dumps"]["reason"],
        result["snapshots"]["state"],
        result["snapshots"]["reason"],
    )


def test_all_ok() -> None:
    result = health(dumps(), snaps())
    assert states(result) == ("ok", "ok", "ok", "ok", "ok")
    # The raw fields ride along for the card.
    assert result["db_dumps"]["result"] == "success"
    assert result["snapshots"]["latest"]["id"] == "snap-1"
    assert result["snapshots"]["count"] == 4


def test_missing_files_are_unknown_not_bad() -> None:
    assert states(health()) == ("warn", "warn", "unknown", "warn", "unknown")
    # No box snapshot at all, or one collected before backups were read.
    assert backups_health(None, NOW)["state"] == "warn"
    assert backups_health({}, NOW)["db_dumps"]["reason"] == "unknown"
    unknown = health()["db_dumps"]
    assert unknown["result"] is None and unknown["finished"] is None


@pytest.mark.parametrize("result", ["exit-code", "timeout", "signal", ""])
def test_dump_failure_is_bad(result: str) -> None:
    assert states(health(dumps(result=result), snaps()))[:3] == (
        "bad",
        "bad",
        "failed",
    )


def test_dump_eight_day_boundary() -> None:
    assert health(dumps(finished=ago(days=8)), snaps())["db_dumps"]["state"] == "ok"
    old = health(dumps(finished=ago(days=8, seconds=1)), snaps())["db_dumps"]
    assert (old["state"], old["reason"]) == ("bad", "old")


def test_snapshot_eight_day_boundary() -> None:
    fresh = snaps(latest=latest(start_time=ago(days=8)))
    assert health(dumps(), fresh)["snapshots"]["state"] == "ok"
    old = snaps(latest=latest(start_time=ago(days=8, seconds=1)))
    assert states(health(dumps(), old))[3:] == ("bad", "old")


def test_checker_two_day_boundary() -> None:
    assert health(dumps(), snaps(checked_at=ago(days=2)))["state"] == "ok"
    stalled = health(dumps(), snaps(checked_at=ago(days=2, seconds=1)))
    assert states(stalled)[3:] == ("warn", "stalled")
    assert stalled["state"] == "warn"


def test_snapshot_bad_cases() -> None:
    cases = {
        "error": snaps(error="AccessDenied", latest=None, policy_state=""),
        "policy": snaps(policy_state="ERROR"),
        "no_snapshot": snaps(latest=None, count=0),
        "snapshot_error": snaps(latest=latest(state="error")),
    }
    for reason, data in cases.items():
        assert states(health(dumps(), data))[3:] == ("bad", reason), reason


def test_bad_wins_over_stalled_checker() -> None:
    # The 2026-10-25 outage seen weeks later: policy in error and checker silent.
    data = snaps(policy_state="ERROR", checked_at=ago(days=30))
    assert states(health(dumps(), data))[3:] == ("bad", "policy")


def test_overall_is_worst_of_the_two() -> None:
    assert health(dumps(), None)["state"] == "warn"
    assert health(dumps(result="timeout"), None)["state"] == "bad"
    assert health(None, snaps(latest=None))["state"] == "bad"


def test_garbled_timestamps_in_stored_data_are_bad_not_a_crash() -> None:
    # Data comes from the store: never trust it blindly.
    assert health(dumps(finished="nope"), snaps())["db_dumps"]["state"] == "bad"
    assert health(dumps(), snaps(checked_at=None))["snapshots"]["state"] == "warn"


# --- API ---------------------------------------------------------------------


def box_snap(backups: dict[str, Any] | None) -> Snapshot:
    data: dict[str, Any] = {"apt": [], "failed_units": [], "disk": {"used_pct": 10}}
    if backups is not None:
        data["backups"] = backups
    return Snapshot.objects.create(
        source="box", subject="box", ok=True, data=data, collected_at=timezone.now()
    )


def real_now_backups(**db_over: Any) -> dict[str, Any]:
    now = timezone.now()
    return {
        "db_dumps": {
            "result": "success",
            "exit": "exited/0",
            "finished": (now - timedelta(days=1)).isoformat(),
            **db_over,
        },
        "snapshots": {
            "checked_at": (now - timedelta(hours=1)).isoformat(),
            "error": "",
            "policy_state": "ENABLED",
            "policy_status": "ENABLED",
            "latest": {
                "id": "snap-1",
                "state": "completed",
                "start_time": (now - timedelta(days=1)).isoformat(),
            },
            "count": 1,
        },
    }


@pytest.mark.django_db
def test_box_endpoint_without_snapshot(auth_client: APIClient) -> None:
    body = auth_client.get("/api/v1/box/").json()
    assert body["backups"]["state"] == "warn"
    assert body["backups"]["db_dumps"]["reason"] == "unknown"
    assert body["backups"]["snapshots"]["latest"] is None


@pytest.mark.django_db
def test_box_endpoint_backups(auth_client: APIClient) -> None:
    box_snap(real_now_backups())
    body = auth_client.get("/api/v1/box/").json()
    backups = body["backups"]
    assert backups["state"] == "ok"
    assert backups["db_dumps"]["result"] == "success"
    assert backups["snapshots"]["latest"]["state"] == "completed"
    assert set(backups["snapshots"]) == {
        "state",
        "reason",
        "checked_at",
        "error",
        "policy_state",
        "policy_status",
        "latest",
        "count",
    }


@pytest.mark.django_db
def test_box_endpoint_failed_dump(auth_client: APIClient) -> None:
    box_snap(real_now_backups(result="exit-code"))
    backups = auth_client.get("/api/v1/box/").json()["backups"]
    assert (backups["state"], backups["db_dumps"]["reason"]) == ("bad", "failed")


@pytest.mark.django_db
def test_overview_backups_state(auth_client: APIClient) -> None:
    assert auth_client.get("/api/v1/overview/").json()["backups"] == {"state": "warn"}
    box_snap(real_now_backups())
    assert auth_client.get("/api/v1/overview/").json()["backups"] == {"state": "ok"}
    box_snap(real_now_backups(result="timeout"))
    assert auth_client.get("/api/v1/overview/").json()["backups"] == {"state": "bad"}


@pytest.mark.django_db
def test_old_box_snapshot_without_backups_is_unknown(auth_client: APIClient) -> None:
    box_snap(None)
    assert auth_client.get("/api/v1/overview/").json()["backups"] == {"state": "warn"}
