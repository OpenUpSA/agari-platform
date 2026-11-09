"""Tests for ``manage.py agari_worker``.

The command exists to make the *comma separated* ``--queue-name`` of
``django_tasks_db`` impossible to get wrong, so the tests pin the derived queue
list and the delegation arguments rather than the worker mechanics (which
``test_task_queue.py`` covers against a real ``DatabaseBackend``).
"""

from __future__ import annotations

from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from apps.core.management.commands.agari_worker import configured_queues

pytestmark = pytest.mark.django_db

DATABASE_TASKS = {
    "default": {
        "BACKEND": "django_tasks_db.backend.DatabaseBackend",
        "QUEUES": ["default", "submissions", "search"],
    }
}


def test_configured_queues_reads_the_tasks_setting():
    assert configured_queues() == ["default", "submissions", "search"]


@override_settings(TASKS={"default": {"BACKEND": "x", "QUEUES": ["alpha", "beta"]}})
def test_configured_queues_honours_a_custom_queue_list():
    assert configured_queues() == ["alpha", "beta"]


@override_settings(TASKS={"default": {"BACKEND": "x"}})
def test_configured_queues_falls_back_to_default():
    assert configured_queues() == ["default"]


@override_settings(TASKS=DATABASE_TASKS)
def test_command_derives_the_queue_list_from_settings():
    with mock.patch("apps.core.management.commands.agari_worker.call_command") as call:
        call_command("agari_worker", "--max-tasks", "1")

    call.assert_called_once()
    assert call.call_args.args == ("db_worker",)
    kwargs = call.call_args.kwargs
    assert kwargs["queue_name"] == "default,submissions,search"
    assert kwargs["max_tasks"] == 1
    assert kwargs["batch"] is False
    assert kwargs["reload"] is False


@override_settings(TASKS=DATABASE_TASKS)
def test_command_accepts_an_explicit_queue_override():
    with mock.patch("apps.core.management.commands.agari_worker.call_command") as call:
        call_command("agari_worker", "--queue-name", "search,submissions", "--batch")

    kwargs = call.call_args.kwargs
    assert kwargs["queue_name"] == "search,submissions"
    assert kwargs["batch"] is True


@override_settings(TASKS=DATABASE_TASKS)
def test_command_forwards_worker_tuning_options():
    with mock.patch("apps.core.management.commands.agari_worker.call_command") as call:
        call_command(
            "agari_worker",
            "--interval",
            "0.5",
            "--exclude-queues",
            "search",
            "--worker-id",
            "worker-1",
        )

    kwargs = call.call_args.kwargs
    assert kwargs["interval"] == 0.5
    assert kwargs["exclude_queues"] == "search"
    assert kwargs["worker_id"] == "worker-1"


def test_command_rejects_a_backend_without_a_worker():
    """The test settings use the immediate backend, which has no worker."""
    with pytest.raises(CommandError, match="has no worker"):
        call_command("agari_worker", "--batch")


def test_command_is_registered():
    from django.core.management import get_commands

    assert get_commands()["agari_worker"] == "apps.core"
