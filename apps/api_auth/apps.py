from django.apps import AppConfig


class ApiAuthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.api_auth"

    def ready(self) -> None:
        # sessions: the password-change receiver; schema: the OpenAPI
        # description of the read-token auth.
        from apps.api_auth import schema, sessions  # noqa: F401
