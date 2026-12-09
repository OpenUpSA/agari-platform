"""Branches of ``apps.core.rbac`` the API tests do not reach."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser

from apps.core import rbac
from apps.core.enums import ProjectRole
from apps.submissions.models import Submission
from tests.conftest import add_project_member

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "helper",
    [
        rbac.roles_for,
        lambda user: rbac.project_ids_for_user(user, ProjectRole.ADMIN),
        rbac.accessible_project_ids,
        rbac.draft_project_ids,
        rbac.own_draft_submission_ids,
    ],
)
def test_anonymous_callers_hold_nothing(project, helper):
    assert helper(AnonymousUser()) == []


def test_a_system_admin_sees_every_projects_drafts(project, system_admin):
    assert rbac.draft_project_ids(system_admin) == [str(project.pk)]


def test_own_drafts_are_listed_once_per_submission(project, user_factory):
    contributor = user_factory("contributor@example.org")
    add_project_member(project, contributor, ProjectRole.CONTRIBUTOR)
    drafts = [
        Submission.objects.create(project=project, submission_name=name, user=contributor)
        for name in ("One", "Two")
    ]

    assert rbac.own_draft_submission_ids(contributor) == sorted(str(d.pk) for d in drafts)


def test_the_engine_reads_memberships_once(project, user_factory, django_assert_num_queries):
    member = user_factory("member@example.org")
    add_project_member(project, member, ProjectRole.ADMIN)
    engine = rbac.PermissionEngine(member)

    assert engine.check("manage_project_users", project).granted
    with django_assert_num_queries(0):
        assert engine.check("manage_project_users", project).granted
