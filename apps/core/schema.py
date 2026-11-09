"""OpenAPI schema generation.

The legacy Flask service published Swagger for every route, so the replacement
must document every route too. drf-spectacular drops plain ``APIView`` classes
that do not expose a serializer — which is most of this codebase, because the
handlers build the legacy response bodies by hand — so a generic object body is
substituted instead. Views can still be refined one at a time with
``@extend_schema`` or by declaring a ``serializer_class``.
"""

from __future__ import annotations

import re

from drf_spectacular.openapi import AutoSchema
from rest_framework.generics import GenericAPIView
from rest_framework.serializers import Serializer


class LegacyBodySerializer(Serializer):
    """Placeholder body: the view returns the legacy shape, documented elsewhere."""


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
            return LegacyBodySerializer()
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
