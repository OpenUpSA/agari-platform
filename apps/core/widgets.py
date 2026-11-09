"""Form widgets shared across the project.

:class:`JSONViewerWidget` is what the admin puts on a ``JSONField``: a
collapsible tree of the document, with the text area it replaced kept intact in
a "Raw JSON" pane, so the field still saves, validates and round-trips exactly
as it did before. The tree is rendered server-side and is therefore there
without JavaScript; the bundled script only adds expand/collapse, filtering,
copying and the pane switch.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from unfold.widgets import UnfoldAdminTextareaWidget

#: Past this many bytes the tree is not plotted at all: the DOM starts costing
#: more than the viewer is worth, and the raw JSON is what you want anyway.
MAX_TREE_BYTES = 512 * 1024

#: Nesting levels that start expanded. The document root is level 0.
DEFAULT_OPEN_DEPTH = 2


def dumps(value: Any) -> str:
    """JSON text for ``value``, indented for reading."""
    return json.dumps(value, indent=2, ensure_ascii=False)


def loads(text: str) -> tuple[Any, bool]:
    """Parse ``text`` into ``(document, parsed)``.

    ``parsed`` is false for anything that is not JSON, including empty text. The
    admin then renders the raw text area on its own and leaves reporting the
    problem to Django's field validation.
    """
    if not text.strip():
        return None, False
    try:
        return json.loads(text), True
    except ValueError:
        return None, False


def measure(document: Any) -> tuple[int, int]:
    """Return ``(nodes, depth)`` for a parsed document. Leaves count as nodes."""
    nodes = 0
    depth = 0
    stack: list[tuple[Any, int]] = [(document, 0)]
    while stack:
        node, level = stack.pop()
        nodes += 1
        depth = max(depth, level)
        if isinstance(node, Mapping):
            stack.extend((child, level + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, level + 1) for child in node)
    return nodes, depth


def summarise(document: Any, size: int) -> dict[str, int]:
    """Header numbers for a document, plus field counts when it is a schema."""
    nodes, depth = measure(document)
    summary = {"size": size, "nodes": nodes, "depth": depth}
    if isinstance(document, Mapping):
        properties = document.get("properties")
        if isinstance(properties, Mapping):
            summary["fields"] = len(properties)
        required = document.get("required")
        if isinstance(required, list):
            summary["required"] = len(required)
    return summary


class JSONViewerWidget(UnfoldAdminTextareaWidget):
    """A text area that also shows its JSON value as a tree.

    Subclasses Unfold's text area widget so the raw pane is indistinguishable
    from every other text area in the admin.
    """

    template_name = "core/widgets/json_viewer.html"

    class Media:
        css = {"all": ("core/css/json_viewer.css",)}
        js = ("core/js/json_viewer.js",)

    def __init__(
        self, attrs: dict[str, Any] | None = None, *, open_depth: int = DEFAULT_OPEN_DEPTH
    ) -> None:
        super().__init__(attrs)
        self.open_depth = open_depth

    def get_context(self, name: str, value: Any, attrs: dict[str, Any] | None) -> dict[str, Any]:
        context = super().get_context(name, value, attrs)
        widget = context["widget"]

        # A closed <details> has nothing focusable in it, and browsers refuse to
        # submit an empty required control they cannot focus to report the
        # problem on. Django's field validation still rejects an empty value.
        widget["attrs"].pop("required", None)

        raw = value if isinstance(value, str) else dumps(value) if value is not None else ""
        document, parsed = loads(raw)
        text = dumps(document) if parsed else raw
        size = len(text.encode())
        too_big = parsed and size > MAX_TREE_BYTES

        widget["value"] = text
        context["viewer"] = {
            "data": document,
            "show_tree": parsed and not too_big,
            "valid": parsed,
            "empty": not raw.strip(),
            "too_big": too_big,
            "size": size,
            "summary": summarise(document, size) if parsed else {"size": size},
            "open_depth": self.open_depth,
        }
        return context
