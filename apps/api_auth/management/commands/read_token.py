from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from apps.api_auth.models import ReadToken
from apps.api_auth.read_token import issue

#: The vhost Django serves in PROD (ALLOWED_HOSTS, deploy/ssm-cloudshell.sh).
PUBLIC_HOST = "fleet-api.foxugly.com"


class Command(BaseCommand):
    help = (
        "Read tokens of Claude's local snapshot (/api/v1/agent/): create (shown "
        "once), list (never the token), revoke."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        create = sub.add_parser("create", help="Create a token; printed once.")
        create.add_argument("name")
        create.add_argument(
            "--header",
            action="store_true",
            help="Print a curl header file: Authorization, Host, X-Forwarded-Proto.",
        )
        sub.add_parser("list", help="Names and dates, never the token.")
        revoke = sub.add_parser("revoke", help="Cut a token's access at once.")
        revoke.add_argument("name")

    def handle(self, *args: object, **options: object) -> None:
        action = options["action"]
        if action == "create":
            self._create(str(options["name"]), bool(options["header"]))
        elif action == "list":
            self._list()
        else:
            self._revoke(str(options["name"]))

    @transaction.atomic
    def _create(self, name: str, header: bool) -> None:
        current = ReadToken.objects.filter(name=name).first()
        if current is not None:
            if current.active:
                raise CommandError(f"Token {name!r} is active: revoke it first.")
            # Keep the revoked row (its dates are the audit trail), free the name.
            current.name = f"{name[:40]}-revoked-{current.pk}"
            current.save(update_fields=["name"])
        _, raw = issue(name)
        if header:
            # A curl header file for http://127.0.0.1:8014: PROD only accepts the
            # public Host and redirects anything not marked https by the proxy.
            # X-Forwarded-Proto is not a proxy marker for the local check.
            self.stdout.write(f"Authorization: Bearer {raw}")
            self.stdout.write(f"Host: {PUBLIC_HOST}")
            self.stdout.write("X-Forwarded-Proto: https")
            return
        self.stderr.write("Shown once: store it now, it cannot be read back.")
        self.stdout.write(raw)

    def _list(self) -> None:
        for t in ReadToken.objects.order_by("created_at"):
            self.stdout.write(
                f"{t.name}\tcreated {t.created_at:%Y-%m-%d %H:%M}"
                f"\tlast used {t.last_used_at or '-'}"
                f"\t{'active' if t.active else f'revoked {t.revoked_at}'}"
            )

    def _revoke(self, name: str) -> None:
        updated = ReadToken.objects.filter(name=name, revoked_at=None).update(
            revoked_at=timezone.now()
        )
        if not updated:
            raise CommandError(f"No active token named {name!r}.")
        self.stdout.write(self.style.SUCCESS(f"Token {name} revoked."))
