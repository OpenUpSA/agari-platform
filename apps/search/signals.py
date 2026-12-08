"""Project and pathogen changes that the search index must follow.

Search documents carry the project's name, privacy and pathogen, and exist
only while the project does. These receivers queue a project sync
(:func:`apps.search.sync.sync_project`) whenever one of those changes, however
the change was made: the API, the Django admin, a shell. Submissions are synced
by the services that change them.

Membership and role changes need nothing here: the search access filter reads
them from the database on every query.
"""

from __future__ import annotations

from django.db.models.signals import post_delete, post_init, post_save
from django.dispatch import receiver

from apps.pathogens.models import Pathogen
from apps.projects.models import Project

from . import sync

#: Project fields copied into (or deciding the existence of) search documents.
PROJECT_FIELDS = ("name", "privacy", "pathogen_id", "deleted_at")


def _snapshot(project: Project) -> tuple:
    return tuple(project.__dict__.get(field) for field in PROJECT_FIELDS)


@receiver(post_init, sender=Project, dispatch_uid="search_project_snapshot")
def remember_project_state(sender, instance: Project, **kwargs) -> None:
    instance._search_state = _snapshot(instance)  # noqa: SLF001


@receiver(post_save, sender=Project, dispatch_uid="search_project_saved")
def project_saved(sender, instance: Project, created: bool, **kwargs) -> None:
    previous = getattr(instance, "_search_state", None)
    current = _snapshot(instance)
    instance._search_state = current  # noqa: SLF001
    if created or previous == current:
        return  # a new project has no documents; nothing indexed changed
    sync.schedule(sync.PROJECT, instance.pk)


@receiver(post_delete, sender=Project, dispatch_uid="search_project_deleted")
def project_deleted(sender, instance: Project, **kwargs) -> None:
    sync.schedule(sync.PROJECT, instance.pk)


@receiver(post_save, sender=Pathogen, dispatch_uid="search_pathogen_saved")
def pathogen_saved(sender, instance: Pathogen, created: bool, **kwargs) -> None:
    if created:
        return
    for project_id in Project.all_objects.filter(pathogen_id=instance.pk).values_list(
        "pk", flat=True
    ):
        sync.schedule(sync.PROJECT, project_id)
