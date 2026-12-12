"""Fabric agent: collection task, colour rules, read endpoint, refresh."""

from __future__ import annotations

from typing import Any

import pytest
from rest_framework.test import APIClient

from apps.collect import store, tasks
from tests.test_api import cell, snap

URL = "/api/v1/fabric-agent/"


def agent(**over: Any) -> dict[str, Any]:
    base = {
        "name": "PC",
        "status": "online",
        "online": True,
        "version": "0.1.0+gabcdefabcdef",
        "commit": "abcdefabcdef",
        "up_to_date": True,
        "reason": "",
        "last_connected_at": None,
        "last_activity_at": None,
    }
    return {**base, **over}


def data(*agents: dict[str, Any]) -> dict[str, Any]:
    return {"expected": {"version": "0.1.0", "commits": {}}, "agents": list(agents)}


@pytest.mark.django_db
def test_task_records_a_snapshot(settings: Any, monkeypatch: Any) -> None:
    settings.FLEET_FABRIC_TOKEN = "fab"
    settings.FLEET_GITHUB_READ_TOKEN = "gh"
    settings.FLEET_FABRIC_URL = "https://fabric.example.com"
    settings.FLEET_FABRIC_REPO = "Foxugly/Fabric"
    seen = {}

    def fake(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return data(agent())

    monkeypatch.setattr(tasks.fabric_agent, "collect_fabric_agent", fake)
    tasks.collect_fabric_agent_task()
    assert seen == {
        "url": "https://fabric.example.com",
        "token": "fab",
        "github_token": "gh",
        "repo": "Foxugly/Fabric",
    }
    assert store.latest("agent", "fabric").ok


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fabric", "github", "missing"),
    [("", "gh", "FLEET_FABRIC_TOKEN"), ("fab", "", "FLEET_GITHUB_READ_TOKEN")],
)
def test_task_without_a_token_records_an_error(
    settings: Any, fabric: str, github: str, missing: str
) -> None:
    settings.FLEET_FABRIC_TOKEN = fabric
    settings.FLEET_GITHUB_READ_TOKEN = github
    tasks.collect_fabric_agent_task()
    latest = store.latest("agent", "fabric")
    assert not latest.ok
    assert latest.error == f"{missing} is not set"


def test_beat_schedule_has_the_agent(settings: Any) -> None:
    got = {v["task"]: v["schedule"] for v in settings.CELERY_BEAT_SCHEDULE.values()}
    assert got["collect_fabric_agent_task"] == 900


@pytest.mark.django_db
def test_up_to_date_agent_is_green() -> None:
    snap("agent", "fabric", data(agent()))
    c = cell("agent", ["fabric"])
    assert (c["state"], c["count"], c["reason"]) == ("green", 0, None)


@pytest.mark.django_db
def test_outdated_agent_is_orange() -> None:
    snap(
        "agent",
        "fabric",
        data(agent(up_to_date=False, reason="behind"), agent(name="other")),
    )
    c = cell("agent", ["fabric"])
    assert (c["state"], c["count"]) == ("orange", 1)
    assert c["reason"] == {"code": "agent_outdated", "params": {"n": 1}}


@pytest.mark.django_db
def test_unverifiable_agent_is_a_note() -> None:
    snap("agent", "fabric", data(agent(up_to_date=None, reason="unknown_commit")))
    c = cell("agent", ["fabric"])
    assert c["state"] == "green"
    assert c["reason"] == {"code": "agent_unverified", "params": {"n": 1}}


@pytest.mark.django_db
def test_offline_agent_does_not_change_the_colour() -> None:
    snap("agent", "fabric", data(agent(online=False, status="offline")))
    assert cell("agent", ["fabric"])["state"] == "green"


@pytest.mark.django_db
def test_no_agent_is_a_note() -> None:
    snap("agent", "fabric", data())
    c = cell("agent", ["fabric"])
    assert c["state"] == "green"
    assert c["reason"] == {"code": "agent_none", "params": {}}


@pytest.mark.django_db
def test_endpoint(auth_client: APIClient) -> None:
    body = auth_client.get(URL).json()
    assert body["cell"]["state"] == "stale" and body["data"] is None
    snap("agent", "fabric", data(agent()))
    body = auth_client.get(URL).json()
    assert body["cell"]["state"] == "green"
    assert body["data"]["agents"][0]["name"] == "PC"


@pytest.mark.django_db
def test_endpoint_requires_auth(api_user: Any) -> None:
    assert APIClient().get(URL).status_code == 401


@pytest.mark.django_db
def test_refresh_queues_the_agent(auth_client: APIClient, monkeypatch: Any) -> None:
    queued = []
    monkeypatch.setattr(
        tasks.collect_fabric_agent_task, "delay", lambda: queued.append(1)
    )
    resp = auth_client.post("/api/v1/refresh/agent/")
    assert resp.status_code == 202 and queued == [1]
