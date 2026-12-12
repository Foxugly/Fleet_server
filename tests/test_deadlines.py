"""Deadlines (« Échéances »): seed, states, TOTP-gated writes, overview summary."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.api_auth.models import MfaDevice
from apps.reminders.models import Deadline
from tests.mfa_helpers import current_code, enroll, login
from tests.test_api import CREDS

URL = "/api/v1/deadlines/"
NO_CODE = {"code": "totp_invalid"}


@pytest.fixture
def secret(api_user: Any) -> str:
    return enroll(api_user)


@pytest.fixture
def client(api_user: Any, secret: str) -> APIClient:
    c = APIClient()
    resp = login(c, CREDS, secret)
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.json()['access']}")
    return c


@pytest.fixture
def code(secret: str):
    def make() -> str:
        MfaDevice.objects.update(last_used_step=None)
        return current_code(secret)

    return make


def today() -> date:
    return timezone.localdate()


def _body(**over: Any) -> dict[str, Any]:
    return {"label": "Cert", "due_on": "2030-01-01", "note": "", **over}


# --- seed --------------------------------------------------------------------


@pytest.mark.django_db
def test_migration_seeds_the_known_deadlines() -> None:
    got = {d.label: d.due_on.isoformat() for d in Deadline.objects.all()}
    assert got == {
        "PAT Dependabot auto-merge (DEPENDABOT_AUTOMERGE_TOKEN)": "2027-10-16",
        "EC2 Instance Savings Plan (t3, eu-west-1)": "2027-10-15",
        "Secret de l'app Entra Flashcards": "2028-12-06",
        "Secret de l'app Entra WPIA": "2028-12-09",
    }
    assert all(d.note for d in Deadline.objects.all())


# --- reads -------------------------------------------------------------------


@pytest.mark.django_db
def test_requires_auth(api_user: Any) -> None:
    assert APIClient().get(URL).status_code == 401


@pytest.mark.django_db
def test_list_sorted_with_days_left_and_state(client: APIClient) -> None:
    Deadline.objects.all().delete()
    Deadline.objects.create(label="far", due_on=today() + timedelta(days=60))
    Deadline.objects.create(label="soon", due_on=today() + timedelta(days=59))
    Deadline.objects.create(label="today", due_on=today())
    Deadline.objects.create(label="past", due_on=today() - timedelta(days=1))
    rows = client.get(URL).json()
    assert [(r["label"], r["days_left"], r["state"]) for r in rows] == [
        ("past", -1, "past"),
        ("today", 0, "soon"),
        ("soon", 59, "soon"),
        ("far", 60, "ok"),
    ]
    assert set(rows[0]) == {
        "id",
        "label",
        "due_on",
        "note",
        "days_left",
        "state",
        "updated_at",
    }


@pytest.mark.django_db
def test_overview_counts_soon_and_past(client: APIClient) -> None:
    Deadline.objects.all().delete()
    Deadline.objects.create(label="a", due_on=today() + timedelta(days=10))
    Deadline.objects.create(label="b", due_on=today() - timedelta(days=10))
    Deadline.objects.create(label="c", due_on=today() + timedelta(days=400))
    body = client.get("/api/v1/overview/").json()
    assert body["deadlines"] == {"soon": 1, "past": 1}


# --- writes ------------------------------------------------------------------


@pytest.mark.django_db
def test_create_needs_a_valid_code(client: APIClient, code: Any) -> None:
    resp = client.post(URL, {**_body(), "totp_code": "000000"}, format="json")
    assert (resp.status_code, resp.json()) == (403, NO_CODE)
    resp = client.post(URL, {**_body(), "totp_code": code()}, format="json")
    assert resp.status_code == 201, resp.content
    assert resp.json()["label"] == "Cert"
    assert Deadline.objects.filter(label="Cert").exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad",
    [
        {"label": ""},
        {"label": "   "},
        {"label": "x" * 121},
        {"label": "a\u0000b"},
        {"due_on": "not-a-date"},
        {"due_on": None},
        {"note": "n" * 301},
    ],
)
def test_validation_comes_before_the_code(
    client: APIClient, code: Any, bad: dict[str, Any]
) -> None:
    resp = client.post(URL, {**_body(**bad), "totp_code": "000000"}, format="json")
    assert resp.status_code == 400


@pytest.mark.django_db
def test_update(client: APIClient, code: Any) -> None:
    d = Deadline.objects.create(label="old", due_on=today())
    url = f"{URL}{d.pk}/"
    resp = client.put(url, {**_body(label="new"), "totp_code": "000000"}, format="json")
    assert resp.status_code == 403
    resp = client.put(
        url, {**_body(label="  new  "), "totp_code": code()}, format="json"
    )
    assert resp.status_code == 200, resp.content
    d.refresh_from_db()
    assert (d.label, d.due_on.isoformat()) == ("new", "2030-01-01")
    assert (
        client.put(
            f"{URL}999999/", {**_body(), "totp_code": code()}, format="json"
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_delete(client: APIClient, code: Any) -> None:
    d = Deadline.objects.create(label="gone", due_on=today())
    url = f"{URL}{d.pk}/delete/"
    assert client.post(url, {"totp_code": "000000"}, format="json").status_code == 403
    assert Deadline.objects.filter(pk=d.pk).exists()
    assert client.post(url, {"totp_code": code()}, format="json").status_code == 204
    assert not Deadline.objects.filter(pk=d.pk).exists()
