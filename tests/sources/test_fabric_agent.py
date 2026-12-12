"""Fabric agent collector: presence from Fabric, expected code from GitHub main."""

import base64

import pytest
import responses

from apps.collect.sources.fabric_agent import (
    collect_fabric_agent,
    parse_agent_version,
)
from apps.collect.sources.http import SourceError

FABRIC = "https://fabric.example.com"
AGENTS_URL = FABRIC + "/api/v1/fleet/agents/"
GH = "https://api.github.com/repos/Foxugly/Fabric"
AGENT_SHA = "a" * 40
SHARED_SHA = "b" * 40
HEAD = "c" * 12

PYPROJECT = '[project]\nname = "fabric-agent"\nversion = "0.1.0"\n'


def agent(**over):
    base = {
        "name": "PC",
        "status": "online",
        "online": True,
        "version": f"0.1.0+g{HEAD}",
        "last_connected_at": "2026-12-12T08:00:00Z",
        "last_activity_at": "2026-12-12T09:00:00Z",
    }
    return {**base, **over}


def mock_github(pyproject=PYPROJECT, compare=None):
    responses.get(
        GH + "/contents/agent/pyproject.toml",
        json={
            "encoding": "base64",
            "content": base64.b64encode(pyproject.encode()).decode(),
        },
    )
    responses.get(
        GH + "/commits",
        json=[{"sha": AGENT_SHA}],
        match=[
            responses.matchers.query_param_matcher(
                {"sha": "main", "path": "agent", "per_page": "1"}
            )
        ],
    )
    responses.get(
        GH + "/commits",
        json=[{"sha": SHARED_SHA}],
        match=[
            responses.matchers.query_param_matcher(
                {"sha": "main", "path": "shared", "per_page": "1"}
            )
        ],
    )
    compare = compare or {}
    for base in (AGENT_SHA, SHARED_SHA):
        status = compare.get(base, "ahead")
        url = f"{GH}/compare/{base}...{HEAD}"
        if status == 404:
            responses.get(url, status=404, json={"message": "Not Found"})
        else:
            responses.get(url, json={"status": status})


def mock_fabric(agents, status=200):
    responses.get(AGENTS_URL, json={"agents": agents}, status=status)


def collect():
    return collect_fabric_agent(
        url=FABRIC, token="fab-tok", github_token="gh-tok", repo="Foxugly/Fabric"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.1.0+g0123456789ab", ("0.1.0", "0123456789ab")),
        ("0.1.0", ("0.1.0", None)),
        ("1.2.3rc1+g" + "f" * 40, ("1.2.3rc1", "f" * 40)),
        ("", (None, None)),
        ("0.1.0+gXYZ", (None, None)),
        ("0.1.0+local", (None, None)),
        ("../../x", (None, None)),
        ("0.1.0+g" + "a" * 41, (None, None)),
    ],
)
def test_parse_agent_version(text, expected):
    assert parse_agent_version(text) == expected


@responses.activate
def test_up_to_date_when_the_commit_contains_main():
    mock_fabric([agent()])
    mock_github(compare={AGENT_SHA: "ahead", SHARED_SHA: "identical"})
    out = collect()
    assert out["expected"] == {
        "repo": "Foxugly/Fabric",
        "branch": "main",
        "version": "0.1.0",
        "commits": {"agent": AGENT_SHA, "shared": SHARED_SHA},
    }
    [a] = out["agents"]
    assert a["up_to_date"] is True
    assert a["reason"] == ""
    assert a["commit"] == HEAD
    assert a["online"] is True
    assert a["last_activity_at"] == "2026-12-12T09:00:00Z"
    # Bearer tokens went to the right hosts only.
    fabric_call = responses.calls[0].request
    assert fabric_call.headers["Authorization"] == "Bearer fab-tok"
    for call in responses.calls[1:]:
        assert call.request.headers["Authorization"] == "Bearer gh-tok"


@responses.activate
@pytest.mark.parametrize("status", ["behind", "diverged"])
def test_outdated_when_behind_a_watched_path(status):
    mock_fabric([agent()])
    mock_github(compare={SHARED_SHA: status})
    [a] = collect()["agents"]
    assert a["up_to_date"] is False
    assert a["reason"] == "behind"


@responses.activate
def test_outdated_when_the_package_version_differs():
    mock_fabric([agent(version=f"0.0.9+g{HEAD}")])
    mock_github()
    [a] = collect()["agents"]
    assert (a["up_to_date"], a["reason"]) == (False, "version")


@responses.activate
def test_unknown_when_the_commit_is_not_on_github():
    mock_fabric([agent()])
    mock_github(compare={AGENT_SHA: 404})
    [a] = collect()["agents"]
    assert (a["up_to_date"], a["reason"]) == (None, "unknown_commit")


@responses.activate
def test_unknown_without_commit_or_with_garbage():
    mock_fabric([agent(name="a", version="0.1.0"), agent(name="b", version="x y z")])
    mock_github()
    got = {a["name"]: (a["up_to_date"], a["reason"]) for a in collect()["agents"]}
    assert got == {"a": (None, "no_commit"), "b": (None, "unparsable")}


@responses.activate
def test_one_compare_per_distinct_commit():
    mock_fabric([agent(name="a"), agent(name="b")])
    mock_github()
    collect()
    compares = [c for c in responses.calls if "/compare/" in c.request.url]
    assert len(compares) == 2  # one per watched path, not per agent


@responses.activate
def test_agent_fields_are_checked_and_capped():
    mock_fabric(
        [
            agent(name="x" * 500, status="weird"),
            "not a dict",
            agent(last_activity_at=123),
        ]
    )
    mock_github()
    agents = collect()["agents"]
    assert len(agents) == 2
    assert len(agents[0]["name"]) == 120
    assert agents[0]["status"] == "unknown"
    assert agents[1]["last_activity_at"] is None


@responses.activate
def test_fabric_refusal_is_a_source_error_without_token():
    mock_fabric([], status=401)
    with pytest.raises(SourceError) as exc:
        collect()
    assert "fab-tok" not in str(exc.value)
    assert "401" in str(exc.value)


@responses.activate
def test_malformed_fabric_answer():
    responses.get(AGENTS_URL, json={"nope": 1})
    with pytest.raises(SourceError):
        collect()


def test_fabric_url_must_be_https():
    with pytest.raises(SourceError):
        collect_fabric_agent(
            url="http://fabric.example.com",
            token="t",
            github_token="g",
            repo="Foxugly/Fabric",
        )
