"""OpenAPI schema generation.

Every route must appear in the schema. drf-spectacular drops plain ``APIView``
classes that do not expose a serializer — which is most of this codebase, because
the handlers build the response bodies by hand — so a generic object body is
substituted instead. Views can still be refined one at a time with
``@extend_schema`` or by declaring a ``serializer_class``.
"""

from __future__ import annotations

import re

from drf_spectacular.openapi import AutoSchema
from rest_framework.generics import GenericAPIView
from rest_framework.serializers import Serializer


class BodySerializer(Serializer):
    """Placeholder body: the response shape is documented elsewhere."""


class AgariAutoSchema(AutoSchema):
    """Keeps every endpoint in the schema, even without a serializer."""

    def _get_serializer(self):  # noqa: ANN202 - matches the parent signature
        view = self.view
        guesses = (
            isinstance(view, GenericAPIView),
            callable(getattr(view, "get_serializer", None)),
            callable(getattr(view, "get_serializer_class", None)),
            hasattr(view, "serializer_class"),
        )
        if not any(guesses):
            return BodySerializer()
        return super()._get_serializer()

    def _tokenize_path(self) -> list[str]:
        """Keep path parameters in the operation id.

        drf-spectacular drops ``{param}`` from the tokenised path, so the list
        and detail routes of one resource collapse onto a single operation id
        and the generator falls back to meaningless numeral suffixes.
        """
        path = re.sub(self.path_prefix, "", self.path, flags=re.IGNORECASE)
        path = re.sub(r"\{(\w+)\}", r"by_\1", path)
        return [token for token in path.strip("/").split("/") if token]


#: The ``2``-suffixed submission spellings kept for one release (see
#: ``apps.submissions.urls.legacy_project_urlpatterns``). They are the same
#: views as the plain paths, so they are left out of the document.
_LEGACY_SUBMISSION_PATH = re.compile(
    r"/(submissions2|upload2|files2|validate2|publish2|unpublish2)(/|$)"
)


def drop_legacy_paths(endpoints, **kwargs):  # noqa: ANN001, ANN201, ARG001 - drf-spectacular hook signature
    """Preprocessing hook: document each submission route once, under its plain path."""
    return [endpoint for endpoint in endpoints if not _LEGACY_SUBMISSION_PATH.search(endpoint[0])]
