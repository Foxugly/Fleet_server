"""Listings behind the inventory form's choices (repos, Sentry projects, locks)."""

import pytest
import responses

from apps.collect.sources import github, sentry
from apps.collect.sources.http import SourceError

GH = "https://api.github.com"
SENTRY_API = "https://de.sentry.io/api/0/"
PROJECTS = f"{SENTRY_API}organizations/org/projects/"
TREE = f"{GH}/repos/Foxugly/x/git/trees/HEAD"


def _repos(*names):
    return [{"full_name": n} for n in names]


@responses.activate
def test_list_repos_merges_token_and_public_repos_keeps_foxugly_sorted():
    page2 = f"{GH}/user/repos?page=2"
    responses.get(
        f"{GH}/user/repos",
        json=_repos("Foxugly/b", "someone/else"),
        headers={"Link": f'<{page2}>; rel="next"'},
    )
    responses.get(page2, json=_repos("Foxugly/a"))
    responses.get(f"{GH}/users/Foxugly/repos", json=_repos("Foxugly/c", "Foxugly/a"))
    assert github.list_repos(token="t") == ["Foxugly/a", "Foxugly/b", "Foxugly/c"]
    assert responses.calls[0].request.headers["Authorization"] == "Bearer t"
    assert "per_page=100" in responses.calls[0].request.url


@responses.activate
def test_list_repos_raises_on_http_error():
    responses.get(f"{GH}/user/repos", status=401)
    with pytest.raises(SourceError):
        github.list_repos(token="t")


@responses.activate
def test_list_lock_files_by_ecosystem():
    tree = [
        {"path": "requirements.txt", "type": "blob"},
        {"path": "backend/requirements.txt", "type": "blob"},
        {"path": "requirements-dev.txt", "type": "blob"},
        {"path": "requirements.txt", "type": "tree"},
        {"path": "frontend/package-lock.json", "type": "blob"},
        {"path": "frontend/node_modules/x/package-lock.json", "type": "blob"},
        {"path": "package.json", "type": "blob"},
    ]
    responses.get(TREE, json={"tree": tree, "truncated": False})
    assert github.list_lock_files("Foxugly/x", token="t") == {
        "python": ["Foxugly/x:backend/requirements.txt", "Foxugly/x:requirements.txt"],
        "npm": ["Foxugly/x:frontend/package-lock.json"],
    }
    assert "recursive=1" in responses.calls[0].request.url


@responses.activate
@pytest.mark.parametrize("status", [404, 409])
def test_list_lock_files_empty_or_missing_repo(status):
    responses.get(TREE, status=status)
    assert github.list_lock_files("Foxugly/x", token="t") == {"python": [], "npm": []}


@responses.activate
def test_list_lock_files_other_errors_raise():
    responses.get(TREE, status=500)
    with pytest.raises(SourceError):
        github.list_lock_files("Foxugly/x", token="t")


@responses.activate
def test_list_sentry_projects_paginates():
    page2 = f"{PROJECTS}?cursor=0:100:0"
    responses.get(
        PROJECTS,
        json=[{"slug": "b-backend"}, {"slug": "a-frontend"}],
        headers={"Link": f'<{page2}>; rel="next"; results="true"; cursor="0:100:0"'},
    )
    responses.get(
        page2,
        json=[{"slug": "c-backend"}, {"name": "no slug"}],
        headers={"Link": f'<{PROJECTS}?cursor=0:200:0>; rel="next"; results="false"'},
    )
    out = sentry.list_projects(token="t", org="org", api=SENTRY_API.rstrip("/"))
    assert out == ["a-frontend", "b-backend", "c-backend"]
    assert responses.calls[0].request.headers["Authorization"] == "Bearer t"


@responses.activate
def test_list_sentry_projects_auth_error():
    responses.get(PROJECTS, status=403)
    with pytest.raises(SourceError, match="authentication failed"):
        sentry.list_projects(token="t", org="org", api=SENTRY_API)
