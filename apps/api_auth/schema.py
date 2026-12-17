"""drf-spectacular description of `ReadTokenAuthentication`."""

from __future__ import annotations

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension


class ReadTokenScheme(OpenApiAuthenticationExtension):
    target_class = "apps.api_auth.read_token.ReadTokenAuthentication"
    name = "readToken"

    def get_security_definition(self, auto_schema: Any) -> dict[str, str]:
        return {"type": "http", "scheme": "bearer", "bearerFormat": "fleetro_…"}
