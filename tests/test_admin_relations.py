"""Admin lists show and filter isolates by submission, project, pathogen and uploader.

Isolates, submissions and files carry their project, pathogen and uploader as
columns and filters; projects, pathogens, organisations and users show how many
submissions and isolates they have, linking to those lists already filtered.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from apps.core.admin_links import changelist_link
from apps.core.enums import FileType, Privacy
from apps.organisations.models import Organisation
from apps.pathogens.models import Pathogen
from apps.projects.models import Project
from apps.submissions.models import Isolate, Submission, SubmissionFile

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(project, user_factory):
    """Two projects, two pathogens, two uploaders, one submission with no pathogen."""
    alice = user_factory("alice@example.org")
    bob = user_factory("bob@example.org")
    mpox = Pathogen.objects.create(name="Mpox", scientific_name="Monkeypox virus")
    other_org = Organisation.objects.create(name="KEMRI", abbreviation="KE")
    other = Project.objects.create(
        name="Mpox watch", organisation=other_org, pathogen=mpox, privacy=Privacy.PUBLIC
    )
    bare = Project.objects.create(
        name="No pathogen yet", organisation=other_org, privacy=Privacy.PUBLIC
    )

    a1 = Submission.objects.create(project=project, submission_name="Alice cholera", user=alice)
    b1 = Submission.objects.create(project=other, submission_name="Bob mpox", user=bob)
    orphan = Submission.objects.create(project=bare, submission_name="Nobody's")
    for n in range(3):
        Isolate.objects.create(submission=a1, isolate_id=f"CHO-{n}", tsv_row=n)
    Isolate.objects.create(submission=b1, isolate_id="MPX-1", tsv_row=1)
    Isolate.objects.create(submission=orphan, isolate_id="ORPHAN-1", tsv_row=1)
    SubmissionFile.objects.create(
        submission=a1, filename="a.fasta", file_type=FileType.FASTA, file_size=1
    )
    return {
        "alice": alice,
        "bob": bob,
        "cholera": project,
        "mpox": other,
        "bare": bare,
        "mpox_pathogen": mpox,
        "kemri": other_org,
        "a1": a1,
        "b1": b1,
    }


def _ids_listed(client, url, **params) -> set[str]:
    body = client.get(url, params).content.decode()
    return set(re.findall(r"\b(?:CHO-\d|MPX-1|ORPHAN-1)\b", body))


def test_isolates_filter_by_project_pathogen_organisation_uploader_and_submission(
    client, superuser, world
):
    client.force_login(superuser)
    url = reverse("admin:submissions_isolate_changelist")
    everything = {"CHO-0", "CHO-1", "CHO-2", "MPX-1", "ORPHAN-1"}
    assert _ids_listed(client, url) == everything

    cholera = {"CHO-0", "CHO-1", "CHO-2"}
    assert _ids_listed(client, url, submission__project__id__exact=world["cholera"].pk) == cholera
    assert _ids_listed(
        client, url, submission__project__pathogen__id__exact=world["mpox_pathogen"].pk
    ) == {"MPX-1"}
    assert _ids_listed(
        client, url, submission__project__organisation__id__exact=world["kemri"].pk
    ) == {"MPX-1", "ORPHAN-1"}
    assert _ids_listed(client, url, submission__user__id__exact=world["alice"].pk) == cholera
    assert _ids_listed(client, url, submission__id__exact=world["b1"].pk) == {"MPX-1"}
    assert _ids_listed(client, url, q="bob@example.org") == {"MPX-1"}

    body = client.get(url).content.decode()
    for column in ("Cholera surveillance", "Mpox", "alice@example.org", "Uploader"):
        assert column in body


def test_the_uploader_filter_offers_only_people_who_uploaded(
    client, superuser, world, user_factory
):
    user_factory("never-uploaded@example.org")
    client.force_login(superuser)
    body = client.get(reverse("admin:submissions_isolate_changelist")).content.decode()
    assert "alice@example.org" in body
    assert "never-uploaded@example.org" not in body
    assert "By uploader" in body and "By user" not in body


def test_submissions_show_pathogen_organisation_and_link_their_isolates(client, superuser, world):
    client.force_login(superuser)
    url = reverse("admin:submissions_submission_changelist")
    body = client.get(url).content.decode()
    assert "Escherichia coli" in body and "KEMRI" in body
    isolates = reverse("admin:submissions_isolate_changelist")
    assert f'href="{isolates}?submission__id__exact={world["a1"].pk}">3</a>' in body

    filtered = client.get(url, {"user__id__exact": world["bob"].pk}).content.decode()
    assert "Bob mpox" in filtered and "Alice cholera" not in filtered
    filtered = client.get(
        url, {"project__pathogen__id__exact": world["mpox_pathogen"].pk}
    ).content.decode()
    assert "Bob mpox" in filtered and "Alice cholera" not in filtered


def test_files_show_project_and_uploader(client, superuser, world):
    client.force_login(superuser)
    url = reverse("admin:submissions_submissionfile_changelist")
    body = client.get(url).content.decode()
    assert "Cholera surveillance" in body and "alice@example.org" in body
    assert (
        "a.fasta"
        not in client.get(url, {"submission__user__id__exact": world["bob"].pk}).content.decode()
    )


@pytest.mark.parametrize(
    ("changelist", "obj", "submissions", "isolates", "sub_param", "iso_param"),
    [
        (
            "projects_project",
            "cholera",
            1,
            3,
            "project__id__exact",
            "submission__project__id__exact",
        ),
        ("projects_project", "bare", 1, 1, "project__id__exact", "submission__project__id__exact"),
        (
            "pathogens_pathogen",
            "mpox_pathogen",
            1,
            1,
            "project__pathogen__id__exact",
            "submission__project__pathogen__id__exact",
        ),
        (
            "organisations_organisation",
            "kemri",
            2,
            2,
            "project__organisation__id__exact",
            "submission__project__organisation__id__exact",
        ),
        ("accounts_user", "alice", 1, 3, "user__id__exact", "submission__user__id__exact"),
    ],
)
def test_counts_link_to_the_filtered_lists(
    client, superuser, world, changelist, obj, submissions, isolates, sub_param, iso_param
):
    client.force_login(superuser)
    body = client.get(reverse(f"admin:{changelist}_changelist")).content.decode()
    pk = world[obj].pk
    sub_url = reverse("admin:submissions_submission_changelist")
    iso_url = reverse("admin:submissions_isolate_changelist")
    assert f'href="{sub_url}?{sub_param}={pk}">{submissions}</a>' in body
    assert f'href="{iso_url}?{iso_param}={pk}">{isolates}</a>' in body


def test_a_row_with_nothing_counts_zero(client, superuser, world):
    client.force_login(superuser)
    body = client.get(reverse("admin:accounts_user_changelist")).content.decode()
    sub_url = reverse("admin:submissions_submission_changelist")
    assert f'href="{sub_url}?user__id__exact={superuser.pk}">0</a>' in body


def test_changelist_link_escapes_its_text():
    html = changelist_link("submissions.isolate", "<b>x</b>", submission__id__exact="1")
    assert "&lt;b&gt;x&lt;/b&gt;" in html
    assert html.endswith(
        'href="/admin/submissions/isolate/?submission__id__exact=1">&lt;b&gt;x&lt;/b&gt;</a>'
    )
