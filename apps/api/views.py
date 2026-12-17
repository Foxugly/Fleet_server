from __future__ import annotations

from django.core.cache import cache
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status as http
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.collect import tasks

from .builders import (
    SITE_SOURCES,
    build_box,
    build_fabric_agent,
    build_overview,
    build_site,
    build_updates,
    subjects_for,
)
from .serializers import (
    BoxSerializer,
    FabricAgentSerializer,
    OverviewSerializer,
    QueuedSerializer,
    SiteDetailSerializer,
    UpdatesSerializer,
)

# Re-exported: seed_demo and its test import them from here.
__all__ = ["SITE_SOURCES", "subjects_for"]

REFRESH_DEDUPE_SECONDS = 60

REFRESH_TASKS = {
    "health": "collect_health",
    "github": "collect_github",
    "sentry": "collect_sentry",
    "box": "collect_box_task",
    "deps": "collect_deps",
    "agent": "collect_fabric_agent_task",
}


class OverviewView(APIView):
    @extend_schema(operation_id="overview_retrieve", responses=OverviewSerializer)
    def get(self, request: Request) -> Response:
        return Response(build_overview())


class UpdatesView(APIView):
    @extend_schema(
        operation_id="updates_retrieve",
        responses=UpdatesSerializer,
        parameters=[
            OpenApiParameter(
                "scope",
                str,
                enum=["shared", "all"],
                required=False,
                description="shared (default): updates of 2+ apps; all: any app.",
            )
        ],
    )
    def get(self, request: Request) -> Response:
        return Response(build_updates(request.query_params.get("scope") or "shared"))


class SiteDetailView(APIView):
    @extend_schema(operation_id="site_retrieve", responses=SiteDetailSerializer)
    def get(self, request: Request, slug: str) -> Response:
        return Response(build_site(slug))


class BoxView(APIView):
    @extend_schema(operation_id="box_retrieve", responses=BoxSerializer)
    def get(self, request: Request) -> Response:
        return Response(build_box())


class FabricAgentView(APIView):
    @extend_schema(
        operation_id="fabric_agent_retrieve", responses=FabricAgentSerializer
    )
    def get(self, request: Request) -> Response:
        return Response(build_fabric_agent())


class RefreshView(APIView):
    throttle_classes = [UserRateThrottle, ScopedRateThrottle]
    throttle_scope = "refresh"

    @extend_schema(
        operation_id="refresh_create", request=None, responses={202: QueuedSerializer}
    )
    def post(self, request: Request, source: str) -> Response:
        task_name = REFRESH_TASKS.get(source)
        if task_name is None:
            raise Http404
        # One queued run per source per minute: a double click (or a script)
        # must not fan the same collection out to the external APIs twice.
        key = f"refresh:{source}"
        if not cache.add(key, 1, timeout=REFRESH_DEDUPE_SECONDS):
            return Response(
                {"queued": source, "already_queued": True},
                status=http.HTTP_202_ACCEPTED,
            )
        try:
            getattr(tasks, task_name).delay()
        except Exception:
            # Nothing was queued (broker down): do not claim "already queued".
            cache.delete(key)
            raise
        return Response({"queued": source}, status=http.HTTP_202_ACCEPTED)
