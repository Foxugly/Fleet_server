"""Inventory read/write API. Every write needs a fresh TOTP code (step-up)."""

from __future__ import annotations

from typing import Any

from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status as http
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.api_auth.mfa import verify_totp
from apps.inventory.models import App, InventoryChange
from apps.inventory.validation import LIST_MAX, REPO_RE, clean_app

from .choices import app_choices
from .serializers import (
    AppChangeSerializer,
    AppChoicesSerializer,
    AppCreateSerializer,
    AppOutSerializer,
    AppUpdateSerializer,
    TotpOnlySerializer,
)

ACTION = InventoryChange.Action


def _out(app: App) -> dict[str, Any]:
    return {
        **app.as_dict(),
        "archived": app.archived,
        "archived_at": app.archived_at,
        "created_at": app.created_at,
        "updated_at": app.updated_at,
    }


def _get_app(slug: str, *, lock: bool = False) -> App:
    qs = App.objects.select_for_update() if lock else App.objects
    app = qs.filter(slug=slug).first()
    if app is None:
        raise Http404
    return app


def _totp_refused() -> Response:
    return Response({"code": "totp_invalid"}, status=http.HTTP_403_FORBIDDEN)


def _step_up_ok(request: Request) -> bool:
    data = request.data if hasattr(request.data, "get") else {}
    code = data.get("totp_code")
    return isinstance(code, str) and verify_totp(request.user, code)


def _audit(request: Request, slug: str, action: str, before: Any, after: Any) -> None:
    InventoryChange.objects.create(
        user=request.user, app_slug=slug, action=action, before=before, after=after
    )


class _WriteThrottled(APIView):
    # Reads keep the default throttles; writes also use the `mfa` scope.
    parser_classes = [JSONParser]
    throttle_scope = "mfa"

    def get_throttles(self) -> list[Any]:
        throttles = super().get_throttles()
        if self.request.method not in ("GET", "HEAD", "OPTIONS"):
            throttles.append(ScopedRateThrottle())
        return throttles


class AppsView(_WriteThrottled):
    @extend_schema(
        operation_id="apps_list",
        description="Every app, archived ones included (see `archived`).",
        responses=AppOutSerializer(many=True),
    )
    def get(self, request: Request) -> Response:
        return Response([_out(a) for a in App.objects.all()])

    @extend_schema(
        operation_id="apps_create",
        description=(
            "Create an app. Needs a fresh `totp_code`, checked after validation "
            "(a 400 does not spend the code). 403 `totp_invalid` if refused."
        ),
        request=AppCreateSerializer,
        responses={201: AppOutSerializer},
    )
    def post(self, request: Request) -> Response:
        # Validation first (no side effect, nothing sensitive): a form error
        # must not spend the TOTP code.
        fields = clean_app(_without_code(request.data))
        if App.objects.filter(slug=fields["slug"]).exists():
            raise ValidationError({"slug": ["This slug already exists."]})
        if not _step_up_ok(request):
            return _totp_refused()
        try:
            with transaction.atomic():
                app = App.objects.create(**fields)
                _audit(request, app.slug, ACTION.CREATE, None, app.audit_dict())
        except IntegrityError:
            raise ValidationError({"slug": ["This slug already exists."]}) from None
        return Response(_out(app), status=http.HTTP_201_CREATED)


class AppDetailView(_WriteThrottled):
    @extend_schema(
        operation_id="apps_retrieve",
        description="One app by slug, archived or not.",
        responses=AppOutSerializer,
    )
    def get(self, request: Request, slug: str) -> Response:
        return Response(_out(_get_app(slug)))

    @extend_schema(
        operation_id="apps_update",
        description=(
            "Replace an app's fields. The slug is immutable: omit it, or send the "
            "same one (else 400). Needs a fresh `totp_code`, checked after "
            "validation."
        ),
        request=AppUpdateSerializer,
        responses={200: AppOutSerializer},
    )
    def put(self, request: Request, slug: str) -> Response:
        _get_app(slug)  # 404 first, then 400s, then the code: none burns it
        data = _without_code(request.data)
        if data.get("slug", slug) != slug:
            raise ValidationError({"slug": ["The slug cannot be changed."]})
        fields = clean_app({**data, "slug": slug})
        if not _step_up_ok(request):
            return _totp_refused()
        with transaction.atomic():
            app = _get_app(slug, lock=True)
            before = app.audit_dict()
            for key, value in fields.items():
                setattr(app, key, value)
            app.save()
            _audit(request, slug, ACTION.UPDATE, before, app.audit_dict())
        return Response(_out(app))


class _ArchiveToggle(_WriteThrottled):
    archive = True

    def _check_state(self, app: App) -> None:
        if app.archived == self.archive:
            state = "already archived" if self.archive else "not archived"
            raise ValidationError({"detail": [f"This app is {state}."]})

    def post(self, request: Request, slug: str) -> Response:
        self._check_state(_get_app(slug))  # 404/400 before the code
        if not _step_up_ok(request):
            return _totp_refused()
        with transaction.atomic():
            app = _get_app(slug, lock=True)
            self._check_state(app)  # re-checked under the row lock
            before = app.audit_dict()
            app.archived_at = timezone.now() if self.archive else None
            app.save()
            action = ACTION.ARCHIVE if self.archive else ACTION.RESTORE
            _audit(request, slug, action, before, app.audit_dict())
        return Response(_out(app))


class AppArchiveView(_ArchiveToggle):
    archive = True

    @extend_schema(
        operation_id="apps_archive",
        description=(
            "Archive an app: it leaves the overview, collection and updates but "
            "its page and history stay readable. Needs a fresh `totp_code`."
        ),
        request=TotpOnlySerializer,
        responses={200: AppOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        return super().post(request, slug)


class AppRestoreView(_ArchiveToggle):
    archive = False

    @extend_schema(
        operation_id="apps_restore",
        description="Restore an archived app. Needs a fresh `totp_code`.",
        request=TotpOnlySerializer,
        responses={200: AppOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        return super().post(request, slug)


class AppChoicesView(APIView):
    @extend_schema(
        operation_id="apps_choices",
        tags=["apps"],
        description=(
            "Values the inventory form offers: the GitHub repos the read token "
            "lists, the Sentry organisation's projects, and the lock files "
            "(`repo:path`) of the `repos` given. Cached about 10 minutes. A "
            "failing or unconfigured source empties its lists and is named in "
            "`unavailable`. Writes are still validated on their own: a stored "
            "value absent from these lists stays valid."
        ),
        parameters=[
            OpenApiParameter(
                "repos",
                str,
                many=True,
                description=(
                    "Repos whose lock files to list (repeat it, or separate "
                    "with commas); none = no lock lookup."
                ),
            )
        ],
        responses=AppChoicesSerializer,
    )
    def get(self, request: Request) -> Response:
        repos: list[str] = []
        for raw in request.query_params.getlist("repos"):
            repos.extend(r.strip() for r in raw.split(",") if r.strip())
        repos = list(dict.fromkeys(repos))
        bad = [r for r in repos if not REPO_RE.match(r)]
        if bad:
            raise ValidationError({"repos": [f"Invalid repo: {bad[0]!r}."]})
        if len(repos) > LIST_MAX:
            raise ValidationError({"repos": [f"At most {LIST_MAX} entries."]})
        return Response(app_choices(repos))


class AppChangesView(APIView):
    @extend_schema(
        operation_id="apps_changes",
        description="The audit trail of one app, newest first.",
        responses=AppChangeSerializer(many=True),
    )
    def get(self, request: Request, slug: str) -> Response:
        _get_app(slug)
        rows = InventoryChange.objects.filter(app_slug=slug).select_related("user")
        return Response(
            [
                {
                    "at": c.at,
                    "user": c.user.get_username() if c.user else None,
                    "action": c.action,
                    "before": c.before,
                    "after": c.after,
                }
                for c in rows
            ]
        )


def _without_code(data: Any) -> dict[str, Any]:
    if not hasattr(data, "items"):
        raise ValidationError({"non_field_errors": ["Expected an object."]})
    return {k: v for k, v in data.items() if k != "totp_code"}
