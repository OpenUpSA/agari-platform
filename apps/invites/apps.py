"""Invitations, magic links and email confirmation app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class InvitesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.invites"
    label = "invites"
    verbose_name = "Invitations, magic links and email confirmation"
