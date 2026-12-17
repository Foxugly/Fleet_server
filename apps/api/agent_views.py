"""Claude's read-only snapshot: local calls with a read token, 404 otherwise.

Nginx blocks `/api/v1/agent/` (deploy/nginx/fleet-api.foxugly.com) and
`ReadTokenAuthentication` refuses anything not sent from the box without proxy
headers; every refusal answers 404 so the endpoint stays invisible. Same bodies
as the SPA (`builders.py`): nothing is collected or written here.
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.api_auth.read_token import ReadTokenAuthentication

from .builders import (
    build_box,
    build_fabric_agent,
    build_overview,
    build_site,
    build_updates,
)
from .serializers import AgentSnapshotSerializer, SiteDetailSerializer


class AgentView(APIView):
    authentication_classes = [ReadTokenAuthentication]
    permission_classes = [IsAuthenticated]
    # Checked after the permission: refused calls never count.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "agent"

    def permission_denied(
        self, request: Request, message: Any = None, code: Any = None
    ) -> None:
        raise NotFound


class AgentSnapshotView(AgentView):
    @extend_schema(
        operation_id="agent_snapshot_retrieve", responses=AgentSnapshotSerializer
    )
    def get(self, request: Request) -> Response:
        return Response(
            {
                "generated_at": timezone.now().isoformat(),
                "overview": build_overview(),
                "updates": build_updates("all"),
                "box": build_box(),
                "fabric_agent": build_fabric_agent(),
            }
        )


class AgentSiteView(AgentView):
    @extend_schema(operation_id="agent_site_retrieve", responses=SiteDetailSerializer)
    def get(self, request: Request, slug: str) -> Response:
        return Response(build_site(slug))
