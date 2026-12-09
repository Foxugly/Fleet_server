"""GET /api/v1/app-choices/: the inventory form's closed lists."""

from __future__ import annotations

from typing import Any

import pytest
import responses
from rest_framework.test import APIClient

URL = "/api/v1/app-choices/"
GH = "https://api.github.com"
SENTRY_API = "https://de.sentry.io/api/0/"
PROJECTS = f"{SENTRY_API}organizations/foxugly-srl/projects/"


def _tree(repo: str) -> str:
    return f"{GH}/repos/{repo}/git/trees/HEAD"


@pytest.fixture
def tokens(settings: Any) -> None:
    settings.FLEET_GITHUB_READ_TOKEN = "gh-token"
    settings.FLEET_SENTRY_TOKEN = "sentry-token"
    settings.FLEET_SENTRY_ORG = "foxugly-srl"
    settings.FLEET_SENTRY_API = SENTRY_API


def _mock_sources() -> None:
    responses.get(f"{GH}/user/repos", json=[{"full_name": "Foxugly/a"}])
    responses.get(f"{GH}/users/Foxugly/repos", json=[{"full_name": "Foxugly/b"}])
    responses.get(PROJECTS, json=[{"slug": "a-backend"}, {"slug": "Bad Slug"}])
    responses.get(
        _tree("Foxugly/a"),
        json={
            "tree": [
                {"path": "requirements.txt", "type": "blob"},
                {"path": "web/package-lock.json", "type": "blob"},
            ]
        },
    )
    responses.get(
        _tree("Foxugly/b"),
        json={"tree": [{"path": "srv/requirements.txt", "type": "blob"}]},
    )


def test_requires_auth(db: Any) -> None:
    assert APIClient().get(URL).status_code == 401


@responses.activate
def test_lists_every_source(auth_client: APIClient, tokens: None) -> None:
    _mock_sources()
    resp = auth_client.get(URL, {"repos": ["Foxugly/a", "Foxugly/b"]})
    assert resp.status_code == 200, resp.content
    assert resp.json() == {
        "repos": ["Foxugly/a", "Foxugly/b"],
        "sentry_projects": ["a-backend"],
        "python_locks": [
            "Foxugly/a:requirements.txt",
            "Foxugly/b:srv/requirements.txt",
        ],
        "npm_locks": ["Foxugly/a:web/package-lock.json"],
        "unavailable": [],
    }


@responses.activate
def test_comma_separated_repos_and_cache(auth_client: APIClient, tokens: None) -> None:
    _mock_sources()
    first = auth_client.get(URL, {"repos": "Foxugly/a, Foxugly/b"}).json()
    calls = len(responses.calls)
    assert auth_client.get(URL, {"repos": "Foxugly/a,Foxugly/b"}).json() == first
    assert len(responses.calls) == calls  # served from the cache
    assert first["npm_locks"] == ["Foxugly/a:web/package-lock.json"]


@responses.activate
def test_no_repos_means_no_tree_lookup(auth_client: APIClient, tokens: None) -> None:
    _mock_sources()
    body = auth_client.get(URL).json()
    assert body["python_locks"] == [] and body["npm_locks"] == []
    assert body["unavailable"] == []
    assert not any("/git/trees/" in c.request.url for c in responses.calls)


@pytest.mark.parametrize(
    "bad", ["Other/a", "Foxugly/../x", "Foxugly/a?x=1", "Foxugly/a/b"]
)
def test_invalid_repo_is_400(auth_client: APIClient, tokens: None, bad: str) -> None:
    with responses.RequestsMock() as mocked:
        resp = auth_client.get(URL, {"repos": ["Foxugly/a", bad]})
        assert resp.status_code == 400
        assert "repos" in resp.json()
        assert len(mocked.calls) == 0


def test_too_many_repos_is_400(auth_client: APIClient, tokens: None) -> None:
    resp = auth_client.get(URL, {"repos": [f"Foxugly/r{i}" for i in range(51)]})
    assert resp.status_code == 400


def test_unconfigured_tokens(auth_client: APIClient, settings: Any) -> None:
    settings.FLEET_GITHUB_READ_TOKEN = ""
    settings.FLEET_SENTRY_TOKEN = ""
    with responses.RequestsMock() as mocked:
        body = auth_client.get(URL, {"repos": "Foxugly/a"}).json()
        assert len(mocked.calls) == 0
    assert body == {
        "repos": [],
        "sentry_projects": [],
        "python_locks": [],
        "npm_locks": [],
        "unavailable": ["repos", "sentry_projects", "python_locks", "npm_locks"],
    }


@responses.activate
def test_failing_sources_do_not_500(auth_client: APIClient, tokens: None) -> None:
    responses.get(f"{GH}/user/repos", status=502)
    responses.get(PROJECTS, json={"unexpected": "shape"})
    responses.get(_tree("Foxugly/a"), status=403)
    resp = auth_client.get(URL, {"repos": "Foxugly/a"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["unavailable"] == [
        "repos",
        "sentry_projects",
        "python_locks",
        "npm_locks",
    ]
    assert body["repos"] == body["sentry_projects"] == body["python_locks"] == []


@responses.activate
def test_failures_are_not_cached(auth_client: APIClient, tokens: None) -> None:
    responses.get(f"{GH}/user/repos", status=502)
    responses.get(PROJECTS, json=[])
    assert auth_client.get(URL).json()["unavailable"] == ["repos"]
    responses.replace(responses.GET, f"{GH}/user/repos", json=[])
    responses.get(f"{GH}/users/Foxugly/repos", json=[{"full_name": "Foxugly/z"}])
    body = auth_client.get(URL).json()
    assert body["repos"] == ["Foxugly/z"] and body["unavailable"] == []
