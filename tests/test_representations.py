"""Offline tests for page representations: ARIA sanitizing, selection and eval metrics."""

import json
import subprocess
import sys

import pytest
from test_evals import finished, hit

from zoro.evals import views
from zoro.evals.checks import Evidence, Requested
from zoro.evals.measure import duplicate_context
from zoro.evals.report import summarize
from zoro.evals.runner import score
from zoro.evals.tasks import TASKS, EvalTask
from zoro.tools.browser import aria
from zoro.tools.browser.page_state import AriaPageState, PageState
from zoro.tools.browser.representations import (
    DEFAULT_REPRESENTATION,
    REPRESENTATIONS,
    AriaSnapshot,
    DomSnapshot,
    create,
)
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

# Real Playwright 1.63 `aria_snapshot(mode="ai")` output shapes, including a single-quoted
# key, escaped quotes, typed values and page text that imitates structure.
RAW = """\
- generic [active] [ref=e1]:
  - main [ref=e4]:
    - 'heading "Reviews: basil" [level=1] [ref=e5]'
    - paragraph [ref=e6]: "- button \\"Cancel\\" [ref=e2]"
    - button "Save\\" [ref=e9]" [ref=e17]: x
    - textbox "Pass" [ref=e20]: hunter2-PASSWORD
    - textbox "Card" [active] [ref=e21]: "4111111111111111"
    - combobox "Topic" [ref=e22]:
      - option "General" [selected]
    - checkbox "Copy" [checked] [ref=e23]
    - link "Help" [ref=f2e3] [cursor=pointer]:
      - /url: /help
"""


def test_sanitize_prefixes_only_structural_refs_with_the_snapshot():
    result = aria.sanitize(RAW, 7, 10_000)
    assert set(result.refs) == {
        f"s7{ref}" for ref in ("e1", "e4", "e5", "e6", "e17", "e20", "e21", "e22", "e23", "f2e3")
    }
    assert result.refs["s7f2e3"] == "f2e3"
    # Refs written by the page inside a name or a value stay text and are never targets.
    assert "s7e2" not in result.refs and "s7e9" not in result.refs
    assert '"- button \\"Cancel\\" [ref=e2]"' in result.snapshot
    assert 'button "Save\\" [ref=e9]" [ref=s7e17]: x' in result.snapshot
    assert "- 'heading \"Reviews: basil\" [level=1] [ref=s7e5]'" in result.snapshot
    assert (result.truncated, result.dropped_lines) == (False, 0)


def test_sanitize_never_sends_typed_input_values():
    result = aria.sanitize(RAW, 1, 10_000)
    assert "hunter2" not in result.snapshot and "4111" not in result.snapshot
    assert '    - textbox "Pass" [ref=s1e20]\n' in result.snapshot  # The field itself stays.
    assert '- combobox "Topic" [ref=s1e22]:\n      - option "General" [selected]' in (
        result.snapshot
    )


def test_sanitize_drops_unparseable_lines_instead_of_passing_them_through():
    raw = '- textbox "A" [ref=e1]: secret\nnot a node: secret2\n- button [ref=x1 >> css=a]'
    result = aria.sanitize(raw, 1, 10_000)
    assert result.snapshot == '- textbox "A" [ref=s1e1]'
    assert result.dropped_lines == 2  # Includes a ref that could inject selector syntax.
    assert result.refs == {"s1e1": "e1"}


def test_sanitize_truncates_at_a_line_and_only_keeps_refs_it_sent():
    raw = "".join(f'- link "Link {i}" [ref=e{i}]\n' for i in range(1, 200))
    result = aria.sanitize(raw, 3, 500)
    assert result.truncated and len(result.snapshot) <= 500
    assert result.snapshot.endswith("]")
    sent = {node.ref for node in aria.nodes(result.snapshot)}
    assert set(result.refs) == sent
    AriaPageState(url="u", title="t", snapshot=aria.sanitize(raw * 10, 1, 8000).snapshot)


def test_parse_line_reads_sanitized_nodes():
    node = aria.parse_line('    - button "Save\\" x" [ref=s2f1e4] [cursor=pointer]: body')
    assert node == aria.AriaNode(4, "button", 'Save" x', "s2f1e4", "body")
    assert aria.parse_line("- button [ref=e4]") is None  # Raw refs are not Zoro IDs.
    assert aria.parse_line("plain text") is None


# --- Views: what the model sees, in any representation -------------------------------------

DOM_VIEW = {
    "url": "http://greenhouse.test/seed-deals",
    "title": "Seed deals",
    "text": "Seed deals",
    "elements": [
        {"id": "s1e1", "role": "button", "name": "Add to cart",
         "attributes": {"context": "Genovese basil seeds"}},
        {"id": "s1e2", "role": "button", "name": "Add to cart",
         "attributes": {"context": "Heirloom tomato seeds"}},
    ],
    "text_truncated": False,
    "elements_truncated": False,
}  # fmt: skip
ARIA_VIEW = {
    "url": "http://greenhouse.test/seed-deals",
    "title": "Seed deals",
    "snapshot": aria.sanitize(
        """\
- main [ref=e1]:
  - generic [ref=e2]:
    - heading "Genovese basil seeds" [level=2] [ref=e3]
    - button "Add to cart" [ref=e4]
  - generic [ref=e5]:
    - heading "Heirloom tomato seeds" [level=2] [ref=e6]
    - button "Add to cart" [ref=e7]
  - link "Home" [ref=e8]:
    - /url: /
  - table [ref=e9]:
    - row [ref=e10]:
      - cell "Portland" [ref=e11]
      - cell "(503) 555-0142" [ref=e12]
  - paragraph [ref=e13]: "Total: $4.25"
""",
        1,
        8000,
    ).snapshot,
    "truncated": False,
}


def test_views_read_both_representations_the_same_way():
    assert [e["id"] for e in views.elements(DOM_VIEW)] == ["s1e1", "s1e2"]
    elements = views.elements(ARIA_VIEW)
    assert [(e["id"], e["role"], e["name"]) for e in elements] == [
        ("s1e4", "button", "Add to cart"),
        ("s1e7", "button", "Add to cart"),
        ("s1e8", "link", "Home"),
    ]
    assert elements[2]["attributes"] == {"href": "/"}
    text = views.text(ARIA_VIEW)
    assert "Portland\t(503) 555-0142" in text  # A table row stays on one line, like innerText.
    assert "Total: $4.25" in text and "[ref=" not in text
    assert views.target_count(DOM_VIEW) == 2 and views.target_count(ARIA_VIEW) == 13
    assert views.size(ARIA_VIEW) == len(json.dumps(ARIA_VIEW))
    assert views.is_view(DOM_VIEW) and views.is_view(ARIA_VIEW)
    assert not views.is_view({"text": "extracted"})


def test_duplicate_context_needs_structure_not_order():
    assert duplicate_context(DOM_VIEW, "Add to cart", "Heirloom tomato seeds")
    assert duplicate_context(ARIA_VIEW, "Add to cart", "Heirloom tomato seeds")
    plain = {**DOM_VIEW, "elements": [{**e, "attributes": {}} for e in DOM_VIEW["elements"]]}
    assert not duplicate_context(plain, "Add to cart", "Heirloom tomato seeds")


# --- Selection: explicit, no fallback ----------------------------------------------------------


def test_representation_selection_is_explicit():
    assert DEFAULT_REPRESENTATION == "dom-snapshot-v2"
    assert REPRESENTATIONS == (
        "dom-snapshot-v2",
        "dom-snapshot-v1",
        "hybrid-context-v1",
        "aria-snapshot-v1",
    )
    built = [create(name) for name in REPRESENTATIONS]
    assert [r.name for r in built] == list(REPRESENTATIONS)
    assert [type(r) for r in built] == [DomSnapshot, DomSnapshot, DomSnapshot, AriaSnapshot]
    assert [(r.context, r.state) for r in built[:3]] == [
        (False, True),
        (False, False),
        (True, False),
    ]
    with pytest.raises(ValueError, match="Unknown page representation"):
        create("aria")


async def test_aria_ids_resolve_only_from_the_latest_capture():
    representation = AriaSnapshot()
    for element_id in ["s1e4", "e4", "s1e4 >> css=button", ""]:
        with pytest.raises(Exception) as error:
            await representation.resolve(page=None, element_id=element_id)
        assert getattr(error.value, "code", None) == "stale_element"


def test_page_view_subclasses_pass_strict_tool_result_validation():
    registry = ToolRegistry()
    register_browser_tools(registry, browser=object())
    spec = next(s for s in registry.specs() if s.name == "browser.get_page_state")
    assert set(spec.result["properties"]) == {"url", "title"}  # Declared as the base view.
    assert list(PageState.model_fields) == [
        "url", "title", "text", "elements", "text_truncated", "elements_truncated",
        "tabs", "notice",  # D138: left out of the output when empty.
    ]  # fmt: skip  # dom-snapshot-v1's field order, and so its prompt bytes, are unchanged.


async def test_browser_tools_revalidate_each_representation_with_its_own_schema():
    class Browser:
        def __init__(self, view):
            self.view = view

        async def get_page_state(self):
            return self.view

    for view in [
        PageState(url="u", title="t", text="x"),
        AriaPageState(url="u", title="t", snapshot="- main"),
    ]:
        registry = ToolRegistry()
        register_browser_tools(registry, Browser(view))
        call = registry.prepare(_call("browser.get_page_state"))
        assert await call.execute() == view
    registry = ToolRegistry()
    register_browser_tools(registry, Browser(object()))
    with pytest.raises(Exception, match="unexpected result type"):
        await registry.prepare(_call("browser.get_page_state")).execute()


def _call(name):
    from zoro.tools.base import ToolCall

    return ToolCall(name=name)


# --- Eval metrics --------------------------------------------------------------------------


def _with_views(state, *pages):
    from zoro.agent.state import Observation, ToolRecord
    from zoro.tools.base import ToolCall

    for page in pages:
        call = ToolCall(name="browser.get_page_state")
        state.tool_calls.append(ToolRecord(call=call, status="succeeded", elapsed_ms=12.0))
        state.observations.append(Observation(call_id=call.id, tool=call.name, data=page))
    return state


def test_score_records_representation_metrics_from_the_observations():
    duplicate = next(t for t in TASKS if t.id == "targeting.duplicate_labels")
    wrong = [
        hit("POST", "/api/cart", {"sku": "basil"}),
        hit("POST", "/api/cart", {"sku": "tomato"}),
    ]
    state = _with_views(finished("Added."), DOM_VIEW, ARIA_VIEW)
    result = score(duplicate, Evidence(state, wrong), total_ms=1)
    assert result.page_views == 2
    assert result.view_chars_max == max(views.size(DOM_VIEW), views.size(ARIA_VIEW))
    assert result.targets_median == (2 + 13) / 2
    assert result.refresh_ms_median == 12.0
    assert result.first_write == "wrong"  # The first click hit a same-label decoy.
    right = [hit("POST", "/api/cart", {"sku": "tomato"})]
    assert score(duplicate, Evidence(finished("Added."), right), total_ms=1).first_write == (
        "intended"
    )
    assert score(duplicate, Evidence(finished("Added."), []), total_ms=1).first_write == "none"
    reading = next(t for t in TASKS if t.id == "reading.soil_ph")
    assert score(reading, Evidence(finished("6"), []), total_ms=1).first_write is None
    summary = summarize([result])
    assert summary.first_writes == {"wrong": 1}
    assert summary.view_chars_median == result.view_chars_median


def test_intended_write_is_the_first_write_check_with_fields():
    task = EvalTask(
        "workflow.example",
        "dev",
        "workflow",
        "Goal",
        (Requested("POST", "/x", count=1), Requested("POST", "/x", {"a": "1"}, count=1)),
        None,
        side_effects=True,
        notes="n",
    )
    first = [hit("POST", "/x", {"a": "2"}), hit("POST", "/x", {"a": "1"})]
    assert score(task, Evidence(finished("ok"), first), total_ms=1).first_write == "wrong"


def test_cli_rejects_an_unknown_representation(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "zoro.evals.cli", "--representation", "vision",
         "--output", str(tmp_path)],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert result.returncode == 2 and "invalid choice" in result.stderr
    assert not any(tmp_path.iterdir())


async def test_aria_capture_marks_a_view_with_withheld_lines_incomplete():
    class Page:
        url = "http://greenhouse.test/"
        frames = ()  # No browser frames/editors: this fake isolates ARIA sanitization.

        def __init__(self, raw):
            self.raw = raw

        async def aria_snapshot(self, mode):
            assert mode == "ai"
            return self.raw

        async def title(self):
            return "t"

    representation = AriaSnapshot()
    clean = await representation.capture(Page('- button "Go" [ref=e1]'), 4)
    assert (clean.snapshot, clean.truncated) == ('- button "Go" [ref=s4e1]', False)
    withheld = await representation.capture(Page('- button "Go" [ref=e1]\n???'), 5)
    assert (withheld.snapshot, withheld.truncated) == ('- button "Go" [ref=s5e1]', True)
