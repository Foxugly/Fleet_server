"""Seed the deadlines known on 2026-12-12 (OPERATIONS.md, ~/.claude/CLAUDE.md).

LOCK_REFRESH_TOKEN is left out: its expiry is not recorded anywhere and GitHub has
no API that reads a personal account's fine-grained PAT expiry. Add it from the SPA.
"""

from datetime import date

from django.db import migrations

SEED = [
    (
        "PAT Dependabot auto-merge (DEPENDABOT_AUTOMERGE_TOKEN)",
        date(2027, 10, 16),
        "Secret Dependabot des 26 dépôts de la flotte : régénérer le PAT puis "
        "gh secret set --app dependabot dans chaque dépôt (OPERATIONS §3.20).",
    ),
    (
        "EC2 Instance Savings Plan (t3, eu-west-1)",
        date(2027, 10, 15),
        "Plan d'un an, 0,0575 $/h. Décider du renouvellement avant cette date "
        "(OPERATIONS §1/§3.24).",
    ),
    (
        "Secret de l'app Entra Flashcards",
        date(2028, 12, 6),
        "Date approximative (≈). Nouveau secret dans Entra, puis SSM /flashcards/prod.",
    ),
    (
        "Secret de l'app Entra WPIA",
        date(2028, 12, 9),
        "Date approximative (≈). Nouveau secret dans Entra, puis SSM /wpia/prod.",
    ),
]


def seed(apps, schema_editor):
    Deadline = apps.get_model("reminders", "Deadline")
    for label, due_on, note in SEED:
        Deadline.objects.get_or_create(
            label=label, defaults={"due_on": due_on, "note": note}
        )


def unseed(apps, schema_editor):
    Deadline = apps.get_model("reminders", "Deadline")
    for label, due_on, _note in SEED:
        Deadline.objects.filter(label=label, due_on=due_on).delete()


class Migration(migrations.Migration):
    dependencies = [("reminders", "0001_initial")]

    operations = [migrations.RunPython(seed, unseed)]
