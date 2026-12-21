from rest_framework import serializers

from .backups import BACKUP_STATES, DB_DUMP_REASONS, SNAPSHOT_REASONS

STATES = ["green", "orange", "red", "stale", "error", "none"]
#: `UpdateBlocker.kind`; named `BlockerKindEnum` in the schema (settings).
BLOCKER_KINDS = ["package", "hold", "cap"]


class ReasonSerializer(serializers.Serializer):
    code = serializers.CharField()
    params = serializers.DictField()


class CellSerializer(serializers.Serializer):
    state = serializers.ChoiceField(choices=STATES)
    count = serializers.IntegerField()
    collected_at = serializers.DateTimeField(allow_null=True)
    error = serializers.CharField(allow_blank=True)
    reason = ReasonSerializer(allow_null=True)
    notes = ReasonSerializer(many=True)


class SiteCellsSerializer(serializers.Serializer):
    health = CellSerializer()
    github = CellSerializer()
    sentry = CellSerializer()
    deps = CellSerializer()


class OverviewSiteSerializer(serializers.Serializer):
    slug = serializers.CharField()
    deployed = serializers.BooleanField()
    cells = SiteCellsSerializer()


class OverviewBoxSerializer(serializers.Serializer):
    box = CellSerializer()


class OverviewDeadlinesSerializer(serializers.Serializer):
    soon = serializers.IntegerField()
    past = serializers.IntegerField()


class OverviewBackupsSerializer(serializers.Serializer):
    state = serializers.ChoiceField(choices=BACKUP_STATES)


class OverviewSerializer(serializers.Serializer):
    generated_at = serializers.DateTimeField()
    box = OverviewBoxSerializer()
    #: How many deadlines are close (< 60 days) or passed: the banner's counts.
    deadlines = OverviewDeadlinesSerializer()
    #: Worst of the DB dumps and disk snapshots (banner when warn or bad).
    backups = OverviewBackupsSerializer()
    sites = OverviewSiteSerializer(many=True)


class SubjectSerializer(serializers.Serializer):
    data = serializers.JSONField(allow_null=True)
    collected_at = serializers.DateTimeField(allow_null=True)
    ok = serializers.BooleanField(allow_null=True)
    error = serializers.CharField(allow_blank=True)


class SourceDetailSerializer(serializers.Serializer):
    cell = CellSerializer()
    items = serializers.DictField(child=SubjectSerializer())


class SiteSourcesSerializer(serializers.Serializer):
    health = SourceDetailSerializer()
    github = SourceDetailSerializer()
    sentry = SourceDetailSerializer()
    deps = SourceDetailSerializer()


class SiteDetailSerializer(serializers.Serializer):
    slug = serializers.CharField()
    archived = serializers.BooleanField()
    repos = serializers.ListField(child=serializers.CharField())
    vhosts = serializers.ListField(child=serializers.CharField())
    deployed = serializers.BooleanField()
    actions_allowed = serializers.BooleanField()
    sources = SiteSourcesSerializer()


class DbDumpsSerializer(serializers.Serializer):
    """Last weekly pg_dump -> S3 run; the fields are null while unknown."""

    state = serializers.ChoiceField(choices=BACKUP_STATES)
    reason = serializers.ChoiceField(choices=DB_DUMP_REASONS)
    #: systemd's $SERVICE_RESULT (success, exit-code, timeout, signal...).
    result = serializers.CharField(allow_null=True)
    exit = serializers.CharField(allow_null=True, allow_blank=True)
    finished = serializers.DateTimeField(allow_null=True)


class LatestSnapshotSerializer(serializers.Serializer):
    id = serializers.CharField(allow_blank=True)
    state = serializers.CharField()
    start_time = serializers.DateTimeField()


class DiskSnapshotsSerializer(serializers.Serializer):
    """Daily check of the DLM policy and its latest automatic snapshot."""

    state = serializers.ChoiceField(choices=BACKUP_STATES)
    reason = serializers.ChoiceField(choices=SNAPSHOT_REASONS)
    checked_at = serializers.DateTimeField(allow_null=True)
    #: The checker's own failure (untrusted plain text, capped), else "".
    error = serializers.CharField(allow_blank=True)
    policy_state = serializers.CharField(allow_null=True, allow_blank=True)
    policy_status = serializers.CharField(allow_null=True, allow_blank=True)
    latest = LatestSnapshotSerializer(allow_null=True)
    count = serializers.IntegerField(allow_null=True)


class BackupsSerializer(serializers.Serializer):
    state = serializers.ChoiceField(choices=BACKUP_STATES)
    db_dumps = DbDumpsSerializer()
    snapshots = DiskSnapshotsSerializer()


class BoxSerializer(serializers.Serializer):
    cell = CellSerializer()
    #: Computed from the latest good box snapshot (« Sauvegardes » card).
    backups = BackupsSerializer()
    data = serializers.JSONField(allow_null=True)
    collected_at = serializers.DateTimeField(allow_null=True)
    ok = serializers.BooleanField(allow_null=True)
    error = serializers.CharField(allow_blank=True)


class QueuedSerializer(serializers.Serializer):
    queued = serializers.CharField()
    already_queued = serializers.BooleanField(required=False)


class UpdateMemberSerializer(serializers.Serializer):
    site = serializers.CharField()
    repo = serializers.CharField()
    lock = serializers.CharField(allow_null=True)
    current = serializers.CharField(allow_null=True)


class UpdateSecuritySerializer(serializers.Serializer):
    alerts = serializers.IntegerField()
    max_severity = serializers.CharField(allow_null=True)


class UpdatePrSerializer(serializers.Serializer):
    repo = serializers.CharField()
    number = serializers.IntegerField()
    url = serializers.CharField()
    checks = serializers.CharField()


class UpdateIssueSerializer(serializers.Serializer):
    repo = serializers.CharField()
    number = serializers.IntegerField()
    url = serializers.CharField()


class UpdateBlockerSerializer(serializers.Serializer):
    #: `package`: an installed package holds the update back; `hold`: the
    #: project's requirements.in caps it on purpose (`package` is then the file
    #: name, `version` is empty and `note` its comment); `cap`: the same bound
    #: written without a comment, an update to decide that blocks nothing.
    kind = serializers.ChoiceField(choices=BLOCKER_KINDS)
    package = serializers.CharField()
    version = serializers.CharField(allow_blank=True)
    newer = serializers.CharField(allow_null=True)
    #: The blocker's declared range (automatic blocks), null for issue-based ones.
    range = serializers.CharField(allow_null=True)
    #: The hold's comment in requirements.in (untrusted plain text), else "".
    note = serializers.CharField(allow_blank=True)


class UpdateBlockedSerializer(serializers.Serializer):
    issues = UpdateIssueSerializer(many=True)
    by = UpdateBlockerSerializer(many=True)


class UpdateGroupSerializer(serializers.Serializer):
    ecosystem = serializers.CharField(allow_null=True)
    package = serializers.CharField()
    # What the group moves: [package], or a family's (`apps.api.updates.FAMILIES`).
    packages = serializers.ListField(child=serializers.CharField())
    latest = serializers.CharField(allow_null=True)
    kind = serializers.CharField(allow_null=True)
    members = UpdateMemberSerializer(many=True)
    security = UpdateSecuritySerializer(allow_null=True)
    branch = serializers.CharField()
    prs = UpdatePrSerializer(many=True)
    progress = serializers.ChoiceField(
        choices=[
            "none",
            "in_progress",
            "possible",
            "blocked",
            "waiting",
            "retry",
        ]
    )
    blocked = UpdateBlockedSerializer(allow_null=True)


class UpdatesSerializer(serializers.Serializer):
    generated_at = serializers.DateTimeField()
    groups = UpdateGroupSerializer(many=True)


class AppOutSerializer(serializers.Serializer):
    slug = serializers.CharField()
    repos = serializers.ListField(child=serializers.CharField())
    vhosts = serializers.ListField(child=serializers.CharField())
    health_path = serializers.CharField()
    sentry_projects = serializers.ListField(child=serializers.CharField())
    python_locks = serializers.ListField(child=serializers.CharField())
    npm_locks = serializers.ListField(child=serializers.CharField())
    deployed = serializers.BooleanField()
    actions_allowed = serializers.BooleanField()
    archived = serializers.BooleanField()
    archived_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class AppUpdateSerializer(serializers.Serializer):
    """Documentation of the PUT body; the rules live in `clean_app`."""

    repos = serializers.ListField(child=serializers.CharField(), required=False)
    vhosts = serializers.ListField(child=serializers.CharField(), required=False)
    health_path = serializers.CharField(required=False, max_length=200)
    sentry_projects = serializers.ListField(
        child=serializers.CharField(), required=False
    )
    python_locks = serializers.ListField(child=serializers.CharField(), required=False)
    npm_locks = serializers.ListField(child=serializers.CharField(), required=False)
    deployed = serializers.BooleanField()
    actions_allowed = serializers.BooleanField()
    totp_code = serializers.CharField()


class AppCreateSerializer(AppUpdateSerializer):
    """Documentation of the POST body: the same plus the (required) slug."""

    slug = serializers.CharField(max_length=64)


class TotpOnlySerializer(serializers.Serializer):
    totp_code = serializers.CharField()


class AppChangeSerializer(serializers.Serializer):
    at = serializers.DateTimeField()
    user = serializers.CharField(allow_null=True)
    action = serializers.CharField()
    before = serializers.JSONField(allow_null=True)
    after = serializers.JSONField(allow_null=True)


class AppChoicesSerializer(serializers.Serializer):
    """What the inventory form may pick from; the server still validates."""

    repos = serializers.ListField(child=serializers.CharField())
    sentry_projects = serializers.ListField(child=serializers.CharField())
    python_locks = serializers.ListField(child=serializers.CharField())
    npm_locks = serializers.ListField(child=serializers.CharField())
    unavailable = serializers.ListField(
        child=serializers.ChoiceField(
            choices=["repos", "sentry_projects", "python_locks", "npm_locks"]
        ),
        help_text="Fields whose source failed or is not configured (list empty).",
    )


class FabricAgentSerializer(serializers.Serializer):
    """`data`: {expected: {repo, branch, version, commits}, agents: [{name, status,
    online, version, commit, up_to_date (true/false/null), reason, last_*_at}]}."""

    cell = CellSerializer()
    data = serializers.JSONField(allow_null=True)
    collected_at = serializers.DateTimeField(allow_null=True)
    ok = serializers.BooleanField(allow_null=True)
    error = serializers.CharField(allow_blank=True)


class AgentSnapshotSerializer(serializers.Serializer):
    """Claude's one-call read (`agent/snapshot/`): the SPA bodies, all updates."""

    generated_at = serializers.DateTimeField()
    overview = OverviewSerializer()
    updates = UpdatesSerializer()
    box = BoxSerializer()
    fabric_agent = FabricAgentSerializer()


DEADLINE_STATES = ["ok", "soon", "past"]


class DeadlineSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    label = serializers.CharField()
    due_on = serializers.DateField()
    note = serializers.CharField(allow_blank=True)
    #: Days until `due_on` (negative once passed), in the server's local date.
    days_left = serializers.IntegerField()
    #: past: passed; soon: less than SOON_DAYS (60) days left; ok otherwise.
    state = serializers.ChoiceField(choices=DEADLINE_STATES)
    updated_at = serializers.DateTimeField()


class DeadlineWriteSerializer(serializers.Serializer):
    """Body of create/update: the fields plus a fresh `totp_code`."""

    label = serializers.CharField(max_length=120)
    due_on = serializers.DateField()
    note = serializers.CharField(max_length=300, allow_blank=True, required=False)
    totp_code = serializers.CharField(write_only=True)

    def validate_label(self, value: str) -> str:
        return _clean_text(value, "label")

    def validate_note(self, value: str) -> str:
        return _clean_text(value, "note", allow_blank=True)


def _clean_text(value: str, field: str, *, allow_blank: bool = False) -> str:
    value = value.strip()
    if not value and not allow_blank:
        raise serializers.ValidationError("This field may not be blank.")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise serializers.ValidationError("Control characters are not allowed.")
    return value
