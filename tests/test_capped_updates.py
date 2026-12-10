"""Upper bounds written without a comment: routine caps, "to decide", not frozen."""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.api.updates import group_updates
from tests.helpers import make_apps
from tests.test_api import cell, snap
from tests.test_held_updates import HOLD, TWO_PY_SITES, py, two_sites
from tests.test_updates import A_LOCK, B_LOCK

CAP = {
    "kind": "cap",
    "package": "requirements.in",
    "version": "",
    "range": "<7",
    "note": "",
    "newer": None,
}
ZORG = {
    "kind": "package",
    "package": "zorglib",
    "version": "2.1.0",
    "range": "<7",
    "newer": None,
}


def fakepdf(*blockers: dict) -> dict:
    item = {"name": "fakepdf", "current": "6.4.0", "latest": "7.0.0", "kind": "major"}
    if blockers:
        item["blocked_by"] = list(blockers)
    return item


# ---------------------------------------------------------------- deps cell


@pytest.mark.django_db
def test_capped_item_counts_as_outdated_not_held() -> None:
    snap("deps", "l", py(fakepdf(CAP)))
    c = cell("deps", ["l"])
    assert c["state"] == "orange" and c["count"] == 1
    assert c["reason"] == {"code": "outdated", "params": {"n": 1}}
    assert c["notes"] == []


@pytest.mark.django_db
def test_capped_and_package_blocked_is_blocked_by_the_package() -> None:
    snap("deps", "l", py(fakepdf(CAP, ZORG)))
    c = cell("deps", ["l"])
    assert c["state"] == "green" and c["count"] == 0
    assert [n["code"] for n in c["notes"]] == ["blocked_updates"]
    assert c["notes"][0]["params"]["by"] == "zorglib"
    assert c["notes"][0]["params"]["version"] == "2.1.0"


# ---------------------------------------------------------------- shared updates


def test_group_capped_everywhere_is_actionable_and_shows_the_cap() -> None:
    deps = {A_LOCK: py(fakepdf(CAP)), B_LOCK: py(fakepdf(CAP))}
    g = group_updates(two_sites(), deps, {})[0]
    assert g["progress"] == "none"
    assert g["blocked"] == {"issues": [], "by": [CAP]}


def test_group_held_on_one_site_capped_on_the_other_is_actionable() -> None:
    held = fakepdf({**HOLD, "range": "<7"})
    deps = {A_LOCK: py(held), B_LOCK: py(fakepdf(CAP))}
    g = group_updates(two_sites(), deps, {})[0]
    assert g["progress"] == "none"
    assert [b["kind"] for b in g["blocked"]["by"]] == ["cap"]


def test_group_capped_and_package_blocked_waits_on_the_package_first() -> None:
    deps = {A_LOCK: py(fakepdf(CAP, ZORG)), B_LOCK: py(fakepdf(CAP))}
    g = group_updates(two_sites(), deps, {})[0]
    assert g["progress"] == "waiting"
    assert [b["kind"] for b in g["blocked"]["by"]] == ["package", "cap"]


def test_group_capped_with_a_lifting_package_is_retry() -> None:
    lifting = {**ZORG, "newer": "3.0.0"}
    deps = {A_LOCK: py(fakepdf(CAP, lifting)), B_LOCK: py(fakepdf(CAP))}
    g = group_updates(two_sites(), deps, {})[0]
    assert g["progress"] == "retry"


@pytest.mark.django_db
def test_updates_endpoint_serialises_cap(auth_client: APIClient) -> None:
    make_apps(TWO_PY_SITES)
    snap("deps", A_LOCK, py(fakepdf(CAP)))
    snap("deps", B_LOCK, py(fakepdf(CAP)))
    body = auth_client.get("/api/v1/updates/").json()
    g = next(g for g in body["groups"] if g["package"] == "fakepdf")
    assert g["progress"] == "none"
    assert g["blocked"]["by"] == [CAP]
