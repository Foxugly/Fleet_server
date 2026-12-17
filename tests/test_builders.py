from __future__ import annotations

from typing import Any

import pytest
from django.http import Http404
from rest_framework.test import APIClient

from apps.api import builders


def _strip(value: Any) -> Any:
    """Drop every `generated_at` (a timestamp of the call, not of the data)."""
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k != "generated_at"}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


@pytest.mark.django_db
def test_builders_match_spa_views(auth_client: APIClient, inventory: None) -> None:
    pairs = [
        (builders.build_overview(), "/api/v1/overview/"),
        (builders.build_updates("all"), "/api/v1/updates/?scope=all"),
        (builders.build_site("alpha"), "/api/v1/sites/alpha/"),
        (builders.build_box(), "/api/v1/box/"),
        (builders.build_fabric_agent(), "/api/v1/fabric-agent/"),
    ]
    for built, url in pairs:
        resp = auth_client.get(url)
        assert resp.status_code == 200, url
        assert _strip(built) == _strip(resp.json()), url


@pytest.mark.django_db
def test_build_site_unknown_raises_404(inventory: None) -> None:
    with pytest.raises(Http404):
        builders.build_site("nope")
