"""The admin JSON viewer.

``apps.core.widgets.JSONViewerWidget`` puts a tree next to the raw text area of
a ``JSONField``: the Schema change page and the Schema inline on the Pathogen
page. The tree is rendered by the template, so most of what matters is checked on
the rendered HTML — keys, types, hints, the ``required`` flags JSON Schema keeps
in ``required``, and that no key or value in a document can escape into the page
as markup.
"""

from __future__ import annotations

import html as html_module
import json
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse

from apps.core.templatetags import json_tree
from apps.core.widgets import JSONViewerWidget, measure, summarise
from apps.pathogens.models import with_column_order

pytestmark = pytest.mark.django_db

SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["isolate_id", "sample_id"],
    "properties": {
        "isolate_id": {"type": "string", "x-hint": "Unique isolate identifier"},
        "sample_id": {"type": "string"},
        "collection_date": {"type": "string", "format": "date", "x-optional": True},
        "host": {"type": "string", "x-optional": True, "enum": ["human", "cattle"]},
    },
}


@dataclass
class Node:
    """A rendered tree node: the text inside it, and the flags badged on it."""

    text: str = ""
    flags: set[str] = field(default_factory=set)


class TreeReader(HTMLParser):
    """Read rendered tree markup into ``{key: Node}``. Nested nodes included."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: dict[str, Node] = {}
        self._stack: list[tuple[str | None, Node]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        node = Node()
        self._stack.append((attributes.get("data-json-key"), node))

        classes = (attributes.get("class") or "").split()
        for flag in ("json-viewer-flag-required", "json-viewer-flag-optional"):
            if flag not in classes:
                continue
            # The innermost element carrying a key owns the flag.
            for key, owner in reversed(self._stack):
                if key is not None:
                    owner.flags.add(flag.removeprefix("json-viewer-flag-"))
                    break

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        key, node = self._stack.pop()
        if key is not None:
            self.nodes[key] = node
        if self._stack:
            self._stack[-1][1].text += node.text

    def handle_data(self, data: str) -> None:
        if self._stack:
            self._stack[-1][1].text += f"{data.strip()} "

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Self-closing tags carry none of the markup being read."""


def read(markup: str) -> dict[str, Node]:
    """Parse rendered viewer markup into its nodes."""
    reader = TreeReader()
    reader.feed(markup)
    reader.close()
    return reader.nodes


def render(value: Any, *, attrs: dict[str, Any] | None = None, **kwargs: Any) -> str:
    """Render the widget the way a bound form field would."""
    return JSONViewerWidget(**kwargs).render(
        "schema", value, attrs={"id": "id_schema", **(attrs or {})}
    )


def decoded(markup: str) -> str:
    """Markup with HTML entities turned back into text."""
    return html_module.unescape(markup)


def textarea_tag(markup: str) -> str:
    """The opening tag of the raw text area."""
    start = markup.index("<textarea")
    return markup[start : markup.index(">", start) + 1]


def root_summary(markup: str) -> str:
    """The content of the first ``<summary>``: the root node's own line."""
    start = markup.index("<summary")
    return markup[start : markup.index("</summary>", start)]


@pytest.fixture
def schema(pathogen):
    """The fixture pathogen, holding this module's schema."""
    pathogen.schema.schema = SCHEMA
    pathogen.schema.save(update_fields=["schema"])
    return pathogen.schema


# ---------------------------------------------------------------------------
# The tree
# ---------------------------------------------------------------------------
def test_tree_shows_keys_types_and_hints():
    markup = render(SCHEMA)
    found = read(markup)

    assert "data-json-viewer-tree" in markup
    assert set(found) >= {"", "type", "required", "properties", "isolate_id", "collection_date"}
    assert "isolate_id" in found["isolate_id"].text
    assert "string" in found["isolate_id"].text
    assert "Unique isolate identifier" in found["isolate_id"].text
    assert "date" in found["collection_date"].text


def test_required_and_optional_flags():
    found = read(render(SCHEMA))

    assert found["isolate_id"].flags == {"required"}
    assert found["sample_id"].flags == {"required"}
    assert found["collection_date"].flags == {"optional"}
    assert found["host"].flags == {"optional"}
    assert found[""].flags == set()


def test_required_only_marks_the_members_of_properties():
    document = {
        "type": "object",
        "required": ["display_name"],
        "properties": {"display_name": {"type": "string"}},
    }
    found = read(render(document))

    assert found["display_name"].flags == {"required"}
    # ``required`` is a keyword of the document here, not a member name.
    assert found["required"].flags == set()
    assert found["type"].flags == set()


def test_required_inside_a_nested_schema():
    document = {
        "type": "object",
        "properties": {
            "sample": {
                "type": "object",
                "required": ["depth"],
                "properties": {"depth": {"type": "number"}, "unit": {"type": "string"}},
            }
        },
    }
    found = read(render(document))

    assert found["depth"].flags == {"required"}
    assert found["unit"].flags == set()


def test_enum_choices_are_listed():
    found = read(render(SCHEMA))

    assert "human" in found["host"].text
    assert "cattle" in found["host"].text


def test_long_enum_lists_are_capped_in_the_summary():
    document = {"type": "string", "enum": [f"choice-{index}" for index in range(12)]}

    markup = render(document)
    summary = root_summary(markup)

    assert "choice-7" in summary
    assert "choice-8" not in summary
    assert "+4" in summary
    # Capping the summary hides nothing: the array itself is still complete.
    assert "choice-11" in read(markup)["enum"].text


def test_keys_named_after_dict_methods_are_rendered():
    document = {"items": [1, 2], "keys": "k", "values": {"nested": True}}
    found = read(render(document))

    assert "[2]" in found["items"].text
    assert "1" in found["items"].text and "2" in found["items"].text
    assert '"k"' in found["keys"].text
    assert "nested" in found["values"].text


def test_scalar_and_empty_documents_still_render():
    assert "json-viewer-value-boolean" in render(False)
    assert "json-viewer-value-number" in render(0)
    assert "[]" in read(render("[]"))[""].text
    assert "{}" in read(render("{}"))[""].text
    assert '"text"' in read(render('"text"'))[""].text


def test_deeply_nested_documents_render():
    document: dict[str, Any] = {"leaf": True}
    for level in range(60):
        document = {f"level{level}": document}

    markup = render(document)

    assert "leaf" in markup
    assert markup.count("data-json-viewer-tree") == 1


def test_document_that_is_not_json_keeps_its_text():
    markup = render("{not json")

    assert "data-json-viewer-tree" not in markup
    assert "not valid JSON" in markup
    assert '<details class="json-viewer-raw" data-json-viewer-raw open>' in markup
    assert "{not json" in markup
    assert textarea_tag(markup)


def test_empty_value_renders_the_raw_pane_open():
    markup = render("")

    assert "data-json-viewer-tree" not in markup
    assert "json-viewer-notice" not in markup
    assert "data-json-viewer-raw open>" in markup


def test_oversized_documents_are_not_plotted(monkeypatch):
    monkeypatch.setattr("apps.core.widgets.MAX_TREE_BYTES", 64)
    document = {"isolate_id": "x" * 100}

    markup = render(document)

    assert "data-json-viewer-tree" not in markup
    assert "too large to plot" in markup
    assert json.dumps(document, indent=2) in decoded(markup)


def test_required_attribute_is_left_off_the_textarea():
    markup = render(SCHEMA, attrs={"required": True})

    assert "required" not in textarea_tag(markup)
    assert 'id="id_schema"' in textarea_tag(markup)


def test_raw_textarea_holds_pretty_printed_json():
    markup = render(SCHEMA)

    assert json.dumps(SCHEMA, indent=2, ensure_ascii=False) in decoded(markup)
    assert markup.count("<textarea") == 1


def test_value_given_as_json_text_is_rendered():
    markup = render(json.dumps(SCHEMA))

    assert "isolate_id" in read(markup)


def test_document_cannot_escape_into_markup():
    document = {
        "</textarea><script>alert('x')</script>": "<img src=x onerror=alert(1)>",
        'quote"': "'",
    }
    markup = render(document)

    assert "<script>" not in markup
    assert "<img" not in markup
    assert markup.count("</textarea>") == 1
    assert "&lt;script&gt;" in markup
    assert "&lt;img" in markup


def test_widget_media_has_the_asset_paths():
    media = JSONViewerWidget().media

    assert "core/css/json_viewer.css" in str(media)
    assert "core/js/json_viewer.js" in str(media)
    assert finders.find("core/css/json_viewer.css")
    assert finders.find("core/js/json_viewer.js")


# ---------------------------------------------------------------------------
# Template filters
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({}, "object"),
        ([], "array"),
        ("text", "string"),
        (1, "number"),
        (1.5, "number"),
        (True, "boolean"),
        (None, "null"),
    ],
)
def test_json_type(value, expected):
    assert json_tree.json_type(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("text", '"text"'), (1, "1"), (True, "true"), (False, "false"), (None, "null")],
)
def test_json_scalar(value, expected):
    assert json_tree.json_scalar(value) == expected


def test_json_scalar_falls_back_to_str():
    class Odd:
        def __str__(self) -> str:
            return "odd"

    assert json_tree.json_scalar(Odd()) == "odd"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("<span>a</span> <span>b</span>", "<span>a</span><span>b</span>"),
        ("<span>a</span>\n            \n<span>b</span>", "<span>a</span><span>b</span>"),
        ("<div>\n  </div>", "<div></div>"),
        # Whitespace inside a text node is content, and stays.
        ("<span>two  words</span> <span>b</span>", "<span>two  words</span><span>b</span>"),
        (
            "<span>a &gt; b &lt; c</span> <span>d</span>",
            "<span>a &gt; b &lt; c</span><span>d</span>",
        ),
        ("no tags at all", "no tags at all"),
    ],
)
def test_compact(markup, expected):
    assert json_tree.compact(markup) == expected


def test_pairs_reads_the_value_not_its_methods():
    document = {"items": [1], "keys": "k", "values": 2}

    assert json_tree.pairs(document) == [("items", [1]), ("keys", "k"), ("values", 2)]
    assert json_tree.pairs(["a", "b"]) == [(0, "a"), (1, "b")]
    assert json_tree.pairs("text") == []


def test_required_for():
    parent = {"required": ["a", "b"]}

    assert json_tree.required_for(parent, "properties") == ["a", "b"]
    assert json_tree.required_for(parent, "items") == []
    assert json_tree.required_for({"properties": {}}, "properties") == []
    assert json_tree.required_for("text", "properties") == []
    assert json_tree.required_for({"required": "a"}, "properties") == []


def test_is_required():
    assert json_tree.is_required("a", ["a"]) is True
    assert json_tree.is_required("a", None) is False
    assert json_tree.is_required("a", []) is False


def test_is_optional_needs_the_literal_flag():
    assert json_tree.is_optional({"x-optional": True}) is True
    assert json_tree.is_optional({"x-optional": "yes"}) is False
    assert json_tree.is_optional("text") is False


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        ({"type": "string"}, "string"),
        ({"type": ["string", "null"]}, "string | null"),
        ({"type": "string", "format": "date"}, "string · date"),
        ({"type": "string", "default": "x"}, 'string · default "x"'),
        ({"description": "A\n  hint"}, "A hint"),
        ({"x-hint": "Hint"}, "Hint"),
        ({"title": "Title"}, "Title"),
        ({"description": "First", "x-hint": "Second"}, "First"),
        ({}, ""),
        ("text", ""),
    ],
)
def test_node_hint(node, expected):
    assert json_tree.node_hint(node) == expected


def test_measure_and_summarise():
    assert measure({"a": {"b": 1}}) == (3, 2)
    assert measure({"a": None}) == (2, 1)
    assert measure({"a": {}}) == (2, 1)
    assert measure("text") == (1, 0)
    assert measure([]) == (1, 0)
    assert summarise({"a": 1}, 9) == {"size": 9, "nodes": 2, "depth": 1}
    assert summarise(SCHEMA, 9)["fields"] == 4
    assert summarise(SCHEMA, 9)["required"] == 2
    assert summarise(["a"], 9) == {"size": 9, "nodes": 2, "depth": 1}


# ---------------------------------------------------------------------------
# The admin
# ---------------------------------------------------------------------------
def test_schema_change_page_renders_the_viewer(client, superuser, schema):
    client.force_login(superuser)

    response = client.get(reverse("admin:pathogens_schema_change", args=[schema.pk]))
    content = response.content.decode()

    assert response.status_code == 200
    assert "data-json-viewer" in content
    assert "data-json-viewer-tree" in content
    assert "Unique isolate identifier" in content
    assert "human" in content
    assert "/static/core/css/json_viewer.css" in content
    assert "/static/core/js/json_viewer.js" in content


def test_pathogen_page_renders_the_inline_viewer(client, superuser, pathogen):
    client.force_login(superuser)

    response = client.get(reverse("admin:pathogens_pathogen_change", args=[pathogen.pk]))
    content = response.content.decode()

    assert response.status_code == 200
    assert "data-json-viewer-tree" in content
    assert "isolate_id" in content


def test_schema_saves_through_the_viewer(client, superuser, schema):
    updated = {"type": "object", "properties": {"isolate_id": {"type": "string"}}}
    client.force_login(superuser)

    response = client.post(
        reverse("admin:pathogens_schema_change", args=[schema.pk]),
        {
            "name": schema.name,
            "pathogen": schema.pathogen_id,
            "description": "",
            "schema": json.dumps(updated),
            "_save": "Save",
        },
    )

    assert response.status_code == 302
    schema.refresh_from_db()
    assert schema.schema == with_column_order(updated)


def test_schema_page_rejects_broken_json(client, superuser, pathogen):
    schema = pathogen.schema
    original = schema.schema
    client.force_login(superuser)

    response = client.post(
        reverse("admin:pathogens_schema_change", args=[schema.pk]),
        {
            "name": schema.name,
            "pathogen": pathogen.pk,
            "description": "",
            "schema": "{not json",
            "_save": "Save",
        },
    )

    assert response.status_code == 200
    schema.refresh_from_db()
    assert schema.schema == original
