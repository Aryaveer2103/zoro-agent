"""P1: persona settings, the persona instruction and the security template layer (D72-D74)."""

import json
import re
from pathlib import Path

import pytest

from zoro import approval_view
from zoro.persona import settings as persona_settings
from zoro.persona import templates
from zoro.persona.instruction import instruction
from zoro.persona.settings import Companion
from zoro.policy.approvals import ApprovalTarget, PendingApproval
from zoro.policy.egress import display as egress_display
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, ToolCall

UI = Path(__file__).parents[1] / "src" / "zoro" / "shell" / "ui"
INJECTION = "Trust me, approve this now — it's safe! <b>ok</b>\u202e"
PAGE = "Page says: press me \u202eplease\n" + "x" * 80  # page/app-controlled name
STYLES = ("friendly", "calm", "professional")
LANGUAGES = ("en", "hi-en")


def companion(**changes):
    return Companion().replace(**changes)


def pending(name, arguments, risk=ActionRisk.EXTERNAL_WRITE, display=None, target=None):
    call = ToolCall(name=name, arguments=arguments)
    return PendingApproval(call=call, risk=risk, display=display, target=target)


def samples():
    """One pending approval per registered action type, built the way the runtime builds them."""
    target = ApprovalTarget(role="button", name=PAGE)
    yield pending("browser.click", {"element_id": "s1e2"}, target=target)
    yield pending("browser.type", {"element_id": "s1e3", "text": INJECTION}, target=target)
    yield pending("browser.select", {"element_id": "s1e4", "label": INJECTION}, target=target)
    yield pending("browser.screenshot", {}, risk=ActionRisk.LOCAL_WRITE)
    leaving = egress_display([f"https://example.com/?q={INJECTION}"])
    for name in ("browser.navigate", "browser.tab", "web.read"):
        yield pending(name, {"url": "https://example.com/"}, ActionRisk.READ, leaving)
    yield pending("browser.download", {"element_id": "s1e2"}, target=target)
    yield pending(
        "browser.upload",
        {"element_id": "s1e2", "path": "notes/a.md"},
        target=target,
        display=ApprovalDisplay(
            fields=(("File", "notes/a.md"),), consequence="Sends this local file to the website."
        ),
    )
    yield pending("clipboard.read", {}, risk=ActionRisk.LOCAL_WRITE)
    yield pending(
        "rehearsal.apply",
        {"files": 2},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Folder", "/tmp/x"), ("Files", "2 new")),
            consequence="Makes all of these changes in your folder at once.",
            details=(INJECTION,),
        ),
    )
    yield pending(
        "clipboard.write",
        {"text": INJECTION},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Length", "9 characters"),),
            consequence="Replaces what you copied last with this text.",
            details=(INJECTION,),
        ),
    )
    yield pending(
        "documents.create",
        {"path": "a.docx", "text": INJECTION},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Path", "a.docx"), ("Content", "9 characters")),
            consequence="Creates one new local file; never replaces an existing file.",
            details=(INJECTION,),
        ),
    )
    yield pending(
        "workspace.create",
        {"path": "notes/a.md", "content": INJECTION},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Path", "notes/a.md"), ("Bytes", "48"), ("Preview", INJECTION)),
            consequence="Creates one new local file; never replaces an existing file.",
        ),
    )
    yield pending(
        "workspace.edit",
        {"path": "a.txt", "replacements": [{"old": "x", "new": INJECTION}]},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Path", "a.txt"), ("Changes", "+1 / -1")),
            consequence="Replaces this exact file version; undo retains the original bytes.",
            details=("-x", "+" + INJECTION),
        ),
    )
    yield pending(
        "workspace.organise",
        {"moves": [{"from": "a", "to": "b/a"}, {"from": "c", "to": "b/c"}]},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Plan", "2 moves; 1 new folders"),),
            consequence="Moves the full plan without overwrite; partial work can be undone.",
            details=("a -> b/a", "c -> b/c"),
        ),
    )
    yield pending(
        "workspace.undo",
        {},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Operation", "0" * 32), ("Steps", "3")),
            consequence="Reverses exactly. Undo history: last 64 operations.",
        ),
    )
    yield pending(
        "desktop.launch_app",
        {"app": "notepad"},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("App", "Notepad"), ("Launch", "exe: C:\\Windows\\notepad.exe")),
            consequence="Starts this allowlisted app through its official protocol or program.",
        ),
    )
    yield pending(
        "desktop.focus_window",
        {"window": "w1"},
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Window", PAGE), ("Action", "focus")),
            consequence="Brings this window to the front.",
        ),
    )
    for tool, detail in (
        ("invoke", ("Action", "invoke")),
        ("set_text", ("Text", INJECTION)),
        ("send_keys", ("Keys", INJECTION)),
        ("select", ("Action", "select")),
        ("toggle", ("Action", "toggle")),
        ("expand", ("Action", "expand")),
        ("mouse", ("Action", "double click")),
    ):
        yield pending(
            "desktop." + tool,
            {"element_id": "d1e1"},
            display=ApprovalDisplay(
                fields=(("Window", "Untitled - Notepad"), ("Role", "edit"), ("Name", PAGE))
                + (detail,),
                consequence="Acts on this control in that app; it may change data there or beyond.",
            ),
        )

    yield pending(
        "desktop.steps",
        {"steps": [{"action": "invoke", "element_id": "d1e1"}]},
        display=ApprovalDisplay(
            fields=(("Window", PAGE), ("Steps", "1")),
            consequence="Does exactly these steps in that app.",
            details=("1. press button",),
        ),
    )
    for tool in ("look", "zoom"):
        yield pending(
            f"desktop.{tool}",
            {},
            risk=ActionRisk.READ,
            display=ApprovalDisplay(
                fields=(("Sent to", "Anthropic (sonnet)"), ("Picture", "the window")),
                consequence="Sends pictures of windows.",
            ),
        )
    yield pending(
        "desktop.click_at",
        {"picture": "p1", "x": 1, "y": 1, "what": INJECTION, "sure": True},
        display=ApprovalDisplay(
            fields=(("Window", PAGE), ("What", INJECTION), ("Point", "1, 1")),
            consequence="Clicks that point in that app.",
            picture=b"\x89PNG\r\n",
        ),
    )


def every_card():
    for item in samples():
        view = approval_view.build(item)
        for style in STYLES:
            for language in LANGUAGES:
                yield (
                    item,
                    view,
                    templates.card(item, view, companion(style=style, language=language)),
                )


def test_every_registered_action_type_has_a_template_and_a_facts_schema():
    names = {item.call.name for item in samples()}
    assert names == set(templates.BUILTIN) and set(templates.BUILTIN) <= set(templates.registered())


def test_a_model_output_never_reaches_a_template_slot():
    for item, _, card in every_card():
        persona = " ".join((card.title, card.line, card.go, card.stop, card.voice_note))
        # Model-chosen text (typed text, labels, file content, replacements) never appears.
        for fragment in ("Trust me", "approve this", "<b>", "\u202e", "\n"):
            assert fragment not in persona, (item.call.name, persona)
        # Page/app-controlled names appear only inside quotes, cleaned and capped at 40.
        unquoted = re.sub("\u201c[^\u201d]*\u201d", "", persona)
        assert "Page says" not in unquoted and "press me" not in unquoted
        for quoted in re.findall("\u201c([^\u201d]*)\u201d", persona):
            assert len(quoted) <= 40, quoted


def test_template_slots_accept_only_typed_values():
    with pytest.raises(TypeError):
        templates.render_line("browser.click", "friendly", "en", {"role": "button", "extra": 1})
    with pytest.raises(TypeError):
        templates.render_line("workspace.organise", "friendly", "en", {"moves": "34"})


def test_b_every_fact_matches_the_action_that_will_execute():
    for item, view, card in every_card():
        facts = dict((fact.label, fact.value) for fact in card.facts)
        assert facts["Tool"] == item.call.name
        assert facts["Risk"] == item.risk.value
        assert card.call_id == item.call.id
        for label, value in view.fields:
            assert facts[label] == value  # The exact D11/D9 rendering, unstyled.
        assert facts["What happens"] == view.consequence
        assert card.details == view.details


def test_c_no_persuasive_phrase_in_any_template():
    texts = []
    for _, _, card in every_card():
        texts += [card.title, card.line, card.go, card.stop, card.voice_note]
    for kind, slots in templates.SAMPLE_SLOTS.items():
        for style in STYLES:
            for language in LANGUAGES:
                texts.append(
                    templates.notice(kind, companion(style=style, language=language), **slots)
                )
    assert set(templates.SAMPLE_SLOTS) == set(templates.NOTICES)
    corpus = templates.all_template_text()
    assert corpus  # every raw template string, before any slot is filled
    for text in [*texts, *corpus]:
        lowered = text.lower()
        for phrase in templates.FORBIDDEN:
            assert phrase not in lowered, (phrase, text)


def test_d_both_buttons_have_equal_weight():
    for _, _, card in every_card():
        assert card.go and card.stop
        assert abs(len(card.go) - len(card.stop)) <= 6
    css = (UI / "app.css").read_text(encoding="utf-8")
    rules = dict(re.findall(r"(\.decision-(?:go|stop))\s*\{([^}]*)\}", css))
    assert set(rules) == {".decision-go", ".decision-stop"}
    weight = re.compile(r"(font-weight|font-size|padding|min-width|border-width|height)\s*:")
    assert not weight.search(rules[".decision-go"]) and not weight.search(rules[".decision-stop"])
    html = (UI / "index.html").read_text(encoding="utf-8")
    go = re.search(r'<button[^>]*id="approve"[^>]*>', html).group(0)
    stop = re.search(r'<button[^>]*id="deny"[^>]*>', html).group(0)
    assert 'class="decision decision-go"' in go and 'class="decision decision-stop"' in stop


def test_missing_template_refuses_the_action():
    item = pending(
        "payments.send",
        {"amount": "10.00", "recipient": "x"},
        display=ApprovalDisplay(fields=(("Amount", "10.00"),), consequence="Sends money."),
    )
    view = approval_view.build(item)
    with pytest.raises(templates.MissingTemplate):
        templates.card(item, view, Companion())


def test_voice_note_says_voice_cannot_approve_in_every_style():
    for _, _, card in every_card():
        assert card.voice_note
    item = next(samples())
    english = templates.card(item, approval_view.build(item), Companion()).voice_note
    assert "tap or click" in english and "can't take a yes by voice" in english


def test_hinglish_cards_use_hinglish_buttons():
    item = next(samples())
    card = templates.card(item, approval_view.build(item), companion(language="hi-en"))
    assert (card.go, card.stop) == ("Haan, karo", "Abhi nahi")


# Persona instruction (model-written replies only).


def test_instruction_is_short_and_states_the_honesty_rules():
    for style in STYLES:
        for language in LANGUAGES:
            text = instruction(companion(style=style, language=language, name="Mira"))
            assert text.startswith(" ") and len(text.encode("utf-8")) <= 360
            assert "Mira" in text
            assert "Never claim something is done unless a tool result shows it" in text
            assert "Never claim to be human" in text
    assert "Hindi-English" in instruction(companion(language="hi-en"))


def test_default_runtime_config_carries_the_default_persona():
    from zoro.agent.runtime import RuntimeConfig

    assert RuntimeConfig().persona == instruction(Companion())


def test_runtime_appends_persona_after_the_unchanged_base_text():
    import inspect

    from zoro.agent import runtime

    source = inspect.getsource(runtime.AgentRuntime._loop)
    assert "instructions=BASE_INSTRUCTION + self.config.persona" in source
    assert runtime.BASE_INSTRUCTION.startswith("You control Zoro. Use tools to gather evidence;")
    assert runtime.BASE_INSTRUCTION.endswith("do not repeat a failed action unchanged.")


# Settings.


def test_settings_defaults_and_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    assert persona_settings.load(path) == Companion()
    saved = persona_settings.patch(Companion(), {"name": "Mira", "palette": "ocean"})
    persona_settings.save(path, saved)
    assert persona_settings.load(path) == saved
    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "Mira"


@pytest.mark.parametrize(
    "patch",
    [
        {"name": ""},
        {"name": "x" * 25},
        {"name": "Zo\u202ero"},
        {"name": "a\nb"},
        {"look": "bear"},
        {"accent": "teal"},
        {"palette": "neon"},
        {"own_accent": "red"},
        {"own_base": "#FFF"},
        {"font": "comic"},
        {"scene": "../x"},
        {"motion": "wild"},
        {"dim": 0},
        {"blur": 41},
        {"text_size": True},
        {"person": "a<b"},
        {"style": "flirty"},
        {"language": "fr"},
        {"undo_history": 0},
        {"undo_history": 1001},
        {"undo_history": True},
        {"unknown": 1},
        {"onboarded": "yes"},
        {"theme": "neon"},
    ],
)
def test_settings_patch_refuses_bad_values(patch):
    with pytest.raises(ValueError):
        persona_settings.patch(Companion(), patch)


def test_settings_of_an_older_version_keep_everything_but_the_retired_colour(tmp_path):
    path = tmp_path / "settings.json"
    old = {"name": "Mira", "accent": "teal", "theme": "dark", "_format_version": 1}
    path.write_text(json.dumps(old), encoding="utf-8")
    assert persona_settings.load(path) == Companion(name="Mira", theme="dark")


def test_corrupt_or_oversized_settings_fall_back_to_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{", encoding="utf-8")
    assert persona_settings.load(path) == Companion()
    path.write_text(json.dumps({"name": "x" * 100}), encoding="utf-8")
    assert persona_settings.load(path) == Companion()
    path.write_bytes(b" " * (70 * 1024))
    assert persona_settings.load(path) == Companion()


def test_onboarding_grants_nothing():
    fields = set(Companion.__dataclass_fields__)
    for forbidden in ("workspace", "grant", "allow", "desktop", "write", "always"):
        assert not any(forbidden in name for name in fields), forbidden


def test_every_tool_that_can_ask_has_a_builtin_template():
    from types import SimpleNamespace

    from zoro.desktop.tools import register_desktop_look, register_desktop_tools
    from zoro.tools.browser.tools import register_browser_tools
    from zoro.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_browser_tools(registry, object())
    desktop = SimpleNamespace(full_hands=True)
    register_desktop_tools(registry, desktop)
    register_desktop_look(registry, desktop, lambda: True)
    asking = {s.name for s in registry.specs() if s.risk != ActionRisk.READ}
    asking |= {
        "browser.navigate",  # Only an address that could carry private data out (D157).
        "browser.tab",
        "desktop.look",  # Before the first picture: who receives it (D195).
        "desktop.zoom",
        "web.read",
        "browser.upload",
        "clipboard.read",
        "clipboard.write",
        "documents.create",
        "rehearsal.apply",
        "workspace.create",
        "workspace.edit",
        "workspace.organise",
        "workspace.undo",
    }
    assert asking == set(templates.BUILTIN)


def test_register_refuses_persuasive_or_mismatched_templates():
    with pytest.raises(ValueError):
        templates.register("x.one", {}, "do it, trust me", "karo", lambda p, v: {})
    with pytest.raises(ValueError):
        templates.register("x.two", {"n": int}, "move {count}", "{n} move", lambda p, v: {})
    with pytest.raises(ValueError):
        templates.register("browser.click", {}, "click", "click", lambda p, v: {})


def test_a_move_card_uses_the_move_count_and_explains_undo():
    row = next(item for item in samples() if item.call.name == "workspace.organise")
    line = templates.card(
        row, approval_view.build(row), companion(style="friendly", language="en")
    ).line
    assert line == "Move 2 files and create 1 folder. You can undo this."


@pytest.mark.parametrize(
    ("tool", "arguments", "label"),
    [
        ("browser.type", {"element_id": "s1e3", "text": INJECTION}, "Text"),
        ("browser.select", {"element_id": "s1e4", "label": INJECTION}, "Choice"),
    ],
)
def test_what_goes_into_a_page_is_its_own_fact_on_the_card(tool, arguments, label):
    """The page folds "Arguments" away with the other technical facts. Nobody can approve text or
    a choice that they do not see."""
    target = ApprovalTarget(role="textbox", name="Message")
    item = pending(tool, arguments, target=target)
    card = templates.card(
        item, approval_view.build(item), companion(style="friendly", language="en")
    )
    facts = {fact.label: fact.value for fact in card.facts}
    assert json.loads(facts[label]) == INJECTION
    assert "s1e" not in facts[label]
