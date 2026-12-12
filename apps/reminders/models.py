"""Deadlines the operator must not miss (token and secret expiries, renewals)."""

from __future__ import annotations

from datetime import date

from django.db import models
from django.utils import timezone

#: A deadline closer than this is highlighted (« soon »); a passed one is « past ».
SOON_DAYS = 60


class Deadline(models.Model):
    label = models.CharField(max_length=120)
    due_on = models.DateField()
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_on", "label"]

    def __str__(self) -> str:
        return f"{self.label} ({self.due_on})"

    def days_left(self, today: date | None = None) -> int:
        return (self.due_on - (today or timezone.localdate())).days

    def state(self, today: date | None = None) -> str:
        days = self.days_left(today)
        if days < 0:
            return "past"
        return "soon" if days < SOON_DAYS else "ok"
