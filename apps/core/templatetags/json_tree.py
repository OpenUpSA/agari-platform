"""Template filters for rendering JSON documents.

Written for the admin JSON viewer (:class:`apps.core.widgets.JSONViewerWidget`);
the contract they serve is documented at the top of
``core/templates/core/widgets/_json_tree.html``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from django import template

register = template.Library()

_BETWEEN_TAGS = re.compile(r">\s+<")


@register.filter
def compact(markup: str) -> str:
    """Drop the whitespace *between* tags, and nothing else.

    A tree of a few thousand nodes is mostly the indentation of the template
    that rendered it, and the viewer lays the nodes out with flexbox, so the
    markup can be squeezed without moving a single pixel. Whitespace inside a
    text node is left alone: Django escapes ``<`` and ``>``, so no value of the
    document being rendered can be mistaken for markup here.
    """
    return _BETWEEN_TAGS.sub("><", markup)


@register.filter
def json_type(value: Any) -> str:
    """JSON type name for ``value``: ``object``, ``array``, ``string``, …"""
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, bool):
        return "boolean"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return "number"
    return "string"


@register.filter
def is_container(value: Any) -> bool:
    """Whether ``value`` is a JSON object or array.

    Asks for the protocols rather than checking ``dict``/``list`` because
    ``json.loads`` can hand back either.
    """
    return hasattr(value, "items") or hasattr(value, "append")


@register.filter
def json_scalar(value: Any) -> str:
    """Render a scalar as JSON: strings quoted, ``true``/``false``/``null``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    try:
        return json.dumps(value, ensure_ascii=False)
    except TypeError:
        return str(value)


@register.filter
def pairs(value: Any) -> list[tuple[Any, Any]]:
    """``[(key, value), …]`` for an object, ``[(index, value), …]`` for an array.

    A filter instead of ``.items`` in the template on purpose: JSON documents
    are free to contain a key named ``items`` (or ``keys``, or ``values``), and
    Django resolves dictionary keys before attributes, so the template would
    silently render the wrong thing.
    """
    if hasattr(value, "items"):
        return [(str(key), item) for key, item in value.items()]
    if hasattr(value, "append"):
        return list(enumerate(value))
    return []


@register.filter
def required_for(parent: Any, key: Any) -> list[str]:
    """Names listed in ``parent["required"]``, but only next to ``properties``.

    In JSON Schema ``required`` applies to the members of ``properties``;
    anywhere else it does not mark the children of ``parent``.
    """
    if key != "properties" or not hasattr(parent, "get"):
        return []
    required = parent.get("required")
    if isinstance(required, list):
        return [str(name) for name in required]
    return []


@register.filter
def is_required(key: Any, required_keys: Any) -> bool:
    """Whether ``key`` is one of the names its parent marked required."""
    return bool(required_keys) and str(key) in required_keys


@register.filter
def is_optional(value: Any) -> bool:
    """Whether a node carries the schemas' explicit ``x-optional`` flag."""
    return hasattr(value, "get") and value.get("x-optional") is True


@register.filter
def node_hint(value: Any) -> str:
    """One line of everything else worth knowing about a schema node.

    The declared type (or types), its ``format``, its default, and the first of
    the description, ``x-hint`` or title that is present.
    """
    if not hasattr(value, "get"):
        return ""
    parts: list[str] = []
    type_name = value.get("type")
    if isinstance(type_name, str):
        parts.append(type_name)
    elif isinstance(type_name, list):
        parts.append(" | ".join(str(name) for name in type_name))
    if value.get("format"):
        parts.append(str(value["format"]))
    if "default" in value:
        parts.append(f"default {json_scalar(value['default'])}")

    for key in ("description", "x-hint", "title"):
        text = value.get(key)
        if isinstance(text, str) and text.strip():
            parts.append(" ".join(text.split()))
            break

    return " · ".join(parts)
