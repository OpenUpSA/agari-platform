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
from django.contrib.auth.models import Group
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
        # The admin keeps some of these fields out of the form entirely
        # (``readonly_fields``), so every one of them is optional here.
        if scope := self.fields.get("scope"):
            scope.choices = [(str(Scope.GLOBAL), _("Global"))]
            scope.initial = str(Scope.GLOBAL)
            scope.disabled = True
            scope.help_text = _(
                "Custom roles are global. Organisation and project roles come from memberships."
            )
        if name := self.fields.get("name"):
            name.widget = UnfoldAdminTextInputWidget()
        if description := self.fields.get("description"):
            description.widget = forms.Textarea(attrs={"rows": 2})
        if key := self.fields.get("key"):
            key.widget = UnfoldAdminTextInputWidget()
            key.help_text = _(
                "Lower-case identifier, e.g. data-steward. Used in API payloads and as the group name."
            )
            # Editing a key would silently change what every existing grant points at.
            if self.instance.pk:
                key.disabled = True
        if self.instance.pk and self.instance.key in ROLE_CATALOGUE:
            # Catalogue roles are code-owned: sync_roles() rewrites these fields.
            for field in ("name", "description"):
                if field in self.fields:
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
        if commit:
            role.save()
            # A global role *is* its group: this is how it gets assigned.
            group, _ = Group.objects.get_or_create(name=role.key)
            if role.group_id != group.pk:
                role.group = group
                role.save(update_fields=["group", "updated_at"])
        return role


__all__ = [
    "CustomRoleForm",
]
