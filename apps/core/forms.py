"""Forms behind the RBAC admin.

One thing here is data rather than code: **custom roles** — a *global* role an
operator invents. Organisation and project roles stay code-owned because they
are granted by membership rows (``OrganisationMembership`` /
``ProjectMembership``), which need a scope the engine and the API both
understand.

Grants are not form data: which roles hold which permission is the registry in
:mod:`apps.core.permissions`.
"""

from __future__ import annotations

import re

from django import forms
from django.utils.translation import gettext_lazy as _
from unfold.widgets import UnfoldAdminTextInputWidget

from .models import RoleDefinition
from .permissions import Scope
from .roles import ROLE_CATALOGUE

#: Role keys end up in ``/info/permissions`` payloads and as Django group names,
#: so they have to stay API-safe.
ROLE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


class CustomRoleForm(forms.ModelForm):
    """Create or edit a role held through a Django group.

    Only custom *global* roles can be created here; catalogue roles have their
    key, scope and system flag frozen.
    """

    class Meta:
        model = RoleDefinition
        fields = ("key", "name", "description", "scope")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        scope = self.fields["scope"]
        scope.choices = [(str(Scope.GLOBAL), _("Global"))]
        scope.initial = str(Scope.GLOBAL)
        scope.disabled = True
        scope.help_text = _(
            "Custom roles are global. Organisation and project roles come from memberships."
        )
        self.fields["name"].widget = UnfoldAdminTextInputWidget()
        self.fields["description"].widget = forms.Textarea(attrs={"rows": 2})
        # The admin shows ``key`` only when adding: once saved it is read-only,
        # since every group and membership points at it.
        if key := self.fields.get("key"):
            key.widget = UnfoldAdminTextInputWidget()
            key.help_text = _(
                "Lower-case identifier, e.g. data-steward. Used in API payloads and as the group name."
            )
        if self.instance.key in ROLE_CATALOGUE:
            # Catalogue roles are code-owned: sync_roles() rewrites these fields.
            for field in ("name", "description"):
                self.fields[field].disabled = True

    def clean_key(self) -> str:
        key = (self.cleaned_data.get("key") or "").strip().lower()
        if key in ROLE_CATALOGUE:
            raise forms.ValidationError(_('"%s" is a built-in role and cannot be redefined.') % key)
        if not ROLE_KEY_PATTERN.match(key):
            raise forms.ValidationError(
                _("Use lower-case letters, digits and dashes, starting with a letter.")
            )
        return key

    def save(self, commit: bool = True) -> RoleDefinition:
        role: RoleDefinition = super().save(commit=False)
        role.scope = str(Scope.GLOBAL)
        role.is_system = False
        # The admin saves with ``commit=False`` and creates the role's group in
        # ``save_model`` (``ensure_role_groups``).
        if commit:
            role.save()
        return role


__all__ = [
    "CustomRoleForm",
]
