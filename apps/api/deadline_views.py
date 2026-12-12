"""Deadlines (« Échéances »): read for any operator, writes need a fresh TOTP code."""

from __future__ import annotations

from typing import Any

from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status as http
from rest_framework.request import Request
from rest_framework.response import Response

from apps.reminders.models import Deadline

from .inventory_views import _step_up_ok, _totp_refused, _WriteThrottled
from .serializers import (
    DeadlineSerializer,
    DeadlineWriteSerializer,
    TotpOnlySerializer,
)


def deadline_out(d: Deadline, today: Any = None) -> dict[str, Any]:
    today = today or timezone.localdate()
    return {
        "id": d.pk,
        "label": d.label,
        "due_on": d.due_on,
        "note": d.note,
        "days_left": d.days_left(today),
        "state": d.state(today),
        "updated_at": d.updated_at,
    }


def deadline_counts() -> dict[str, int]:
    today = timezone.localdate()
    states = [d.state(today) for d in Deadline.objects.all()]
    return {"soon": states.count("soon"), "past": states.count("past")}


def _valid(request: Request) -> dict[str, Any]:
    ser = DeadlineWriteSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    fields = dict(ser.validated_data)
    fields.pop("totp_code", None)
    fields.setdefault("note", "")
    return fields


def _get(pk: int) -> Deadline:
    d = Deadline.objects.filter(pk=pk).first()
    if d is None:
        raise Http404
    return d


class DeadlinesView(_WriteThrottled):
    @extend_schema(
        operation_id="deadlines_list",
        description="Every deadline, soonest first, with `days_left` and `state`.",
        responses=DeadlineSerializer(many=True),
    )
    def get(self, request: Request) -> Response:
        today = timezone.localdate()
        return Response([deadline_out(d, today) for d in Deadline.objects.all()])

    @extend_schema(
        operation_id="deadlines_create",
        description=(
            "Create a deadline. Needs a fresh `totp_code`, checked after "
            "validation (a 400 does not spend the code). 403 `totp_invalid`."
        ),
        request=DeadlineWriteSerializer,
        responses={201: DeadlineSerializer},
    )
    def post(self, request: Request) -> Response:
        fields = _valid(request)
        if not _step_up_ok(request):
            return _totp_refused()
        d = Deadline.objects.create(**fields)
        return Response(deadline_out(d), status=http.HTTP_201_CREATED)


class DeadlineDetailView(_WriteThrottled):
    @extend_schema(
        operation_id="deadlines_update",
        description="Replace a deadline's fields. Needs a fresh `totp_code`.",
        request=DeadlineWriteSerializer,
        responses={200: DeadlineSerializer},
    )
    def put(self, request: Request, pk: int) -> Response:
        d = _get(pk)  # 404 first, then 400s, then the code: none burns it
        fields = _valid(request)
        if not _step_up_ok(request):
            return _totp_refused()
        for key, value in fields.items():
            setattr(d, key, value)
        d.save()
        return Response(deadline_out(d))


class DeadlineDeleteView(_WriteThrottled):
    @extend_schema(
        operation_id="deadlines_delete",
        description="Delete a deadline. Needs a fresh `totp_code`.",
        request=TotpOnlySerializer,
        responses={204: None},
    )
    def post(self, request: Request, pk: int) -> Response:
        d = _get(pk)
        if not _step_up_ok(request):
            return _totp_refused()
        d.delete()
        return Response(status=http.HTTP_204_NO_CONTENT)
