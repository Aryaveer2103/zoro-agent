"""U.1 page behaviour in real Chromium with a stand-in bridge (marker: browser)."""

import json
import statistics

import pytest
from ui_harness import COMPANION, VOICE, base_view, calls, open_page, set_view

from zoro.persona.settings import Companion
from zoro.shell import looks

pytestmark = pytest.mark.browser

CARD = {
    "call_id": "a" * 32,
    "tool": "browser.click",
    "risk": "external_write",
    "fields": [
        ["Target", 'button "Close account" (element s1e2)'],
        ["Arguments", '{"element_id": "s1e2"}'],
    ],
    "details": [],
    "consequence": "it may change the page or send something to this website",
    "arming_ms": 600,
    "title": "Before I do this",
    "line": "I'd like to click the button “Close account” on this page.",
    "go": "Go ahead",
    "stop": "Not now",
    "voice_note": "I'll need you to tap or click for this one — I can't take a yes by voice.",
    "facts": [["Tool", "browser.click"], ["Risk", "external_write"]],
}


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        chromium = p.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser):
    page = browser.new_page(viewport={"width": 960, "height": 680})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    open_page(page)
    yield page
    assert errors == []
    page.close()


def finished(answer):
    return base_view(
        result={
            "status": "completed",
            "verification": "unverified",
            "text": answer,
            "line": "Finished, but I couldn't check this against a source.",
            "answer": answer,
            "files": [],
        }
    )


def test_markdown_never_runs_or_inserts_html(page):
    hostile = (
        '<script>window.__pwned = 1</script> <img src=x onerror="window.__pwned=2">\n\n'
        "[click](javascript:alert(1)) [ok](https://example.com/a) ‮evil\n\n"
        "```\n<b>code</b>\n```"
    )
    set_view(page, base_view())
    page.click("#tab-chat")
    page.fill("#command", "hi")
    page.press("#command", "Enter")
    set_view(page, finished(hostile))
    assert page.evaluate("() => window.__pwned") is None
    bubble = page.locator(".answer").last
    assert bubble.locator("script, img, b").count() == 0
    assert "<script>" in bubble.inner_text() and "<b>code</b>" in bubble.inner_text()
    links = bubble.locator(".link-button")
    assert links.count() == 1 and "example.com" in links.first.inner_text()
    assert bubble.locator(".ctl").first.inner_text() == "U+202E"
    links.first.click()
    assert ["open_link", "https://example.com/a"] in calls(page)


def test_card_needs_arming_and_a_deliberate_choice(page):
    set_view(page, base_view(running=True, approval=CARD))
    page.keyboard.press("Control+Enter")  # Inside the 600 ms arming delay: ignored.
    page.click("#approve")
    assert not [c for c in calls(page) if c[0] in ("approve", "deny")]
    page.wait_for_timeout(650)
    page.keyboard.press("Enter")  # Plain Enter never decides.
    assert not [c for c in calls(page) if c[0] in ("approve", "deny")]
    page.keyboard.press("Control+Enter")
    assert ["approve", "a" * 32] in calls(page)


def test_esc_on_a_card_is_not_now_and_focus_starts_on_not_now(page):
    set_view(page, base_view(running=True, approval=CARD))
    assert page.evaluate("() => document.activeElement.id") == "deny"
    page.wait_for_timeout(650)
    page.keyboard.press("Escape")
    assert ["deny", "a" * 32] in calls(page)


def test_both_choices_have_equal_visual_weight(page):
    set_view(page, base_view(running=True, approval=CARD))
    styles = page.evaluate(
        """() => ['approve', 'deny'].map((id) => {
            const s = getComputedStyle(document.getElementById(id));
            const r = document.getElementById(id).getBoundingClientRect();
            return [s.fontWeight, s.fontSize, s.backgroundColor, s.borderTopWidth,
                    s.borderTopColor, s.color, Math.round(r.width), Math.round(r.height)];
        })"""
    )
    assert styles[0] == styles[1]


def test_card_shows_template_line_facts_and_voice_note(page):
    set_view(page, base_view(running=True, approval=CARD))
    assert page.inner_text("#card-line") == CARD["line"]
    assert page.inner_text("#card-voice").endswith("can't take a yes by voice.")
    page.locator("#card-technical summary").click()
    assert page.locator("#card-facts dt").all_inner_texts() == ["Tool", "Risk"]
    set_view(page, base_view(running=True, approval=dict(CARD, call_id="b" * 32), voice=None))
    assert page.is_hidden("#card-voice")


def test_palette_opens_fast_filters_and_closes_one_level(page):
    set_view(page, base_view())
    samples = []
    for _ in range(20):
        page.keyboard.press("Control+k")
        assert page.evaluate("() => document.activeElement.id") == "palette-input"
        page.keyboard.press("Escape")
        page.wait_for_timeout(140)
    samples = page.evaluate("() => window.zoroMetrics.menuOpen")
    assert len(samples) >= 20 and statistics.median(samples) < 50, samples
    page.keyboard.press("Control+k")
    page.keyboard.type("dark")
    page.keyboard.press("Enter")
    assert ["settings", {"theme": "dark"}] in calls(page)
    page.wait_for_selector("#palette-overlay", state="hidden", timeout=1000)


def test_palette_has_no_approve_or_deny_action(page):
    page.keyboard.press("Control+k")
    labels = page.locator("#palette-list .item .label").all_inner_texts()
    lowered = [label.lower() for label in labels]
    assert lowered and not any("approve" in x or "go ahead" in x or "deny" in x for x in lowered)


def test_slash_menu_and_history(page):
    set_view(page, base_view())
    page.click("#command")
    page.keyboard.type("/rou")
    assert page.is_visible("#slash-menu")
    page.keyboard.press("Enter")
    assert page.get_attribute("#tab-autonomy", "aria-selected") == "true"
    page.click("#tab-chat")
    page.fill("#command", "first message")
    page.press("#command", "Enter")
    page.press("#command", "ArrowUp")
    assert page.input_value("#command") == "first message"


def test_shift_enter_is_a_new_line(page):
    set_view(page, base_view())
    page.click("#command")
    page.keyboard.type("line one")
    page.keyboard.press("Shift+Enter")
    page.keyboard.type("line two")
    assert page.input_value("#command") == "line one\nline two"
    assert not [c for c in calls(page) if c[0] == "submit"]


def first_run(**changes):
    return base_view(companion=dict(COMPANION, onboarded=False), **changes)


def test_first_run_grants_nothing_and_never_submits_speech(page):
    set_view(page, first_run())
    assert page.is_visible("#onboarding-overlay")
    page.click("#ob-next")
    heard = dict(base_view()["voice"], final={"id": 7, "text": "hello there", "confident": True})
    set_view(page, first_run(voice=heard))
    page.click("#ob-next")
    assert page.inner_text("#ob-count") == "3 of 3"
    page.click("#ob-skip")
    assert page.is_hidden("#onboarding-overlay")
    names = {c[0] for c in calls(page)}
    assert names == {"settings"}, names
    assert ["settings", {"onboarded": True}] in calls(page)


def test_first_run_ends_with_one_safe_task_the_person_starts(page):
    set_view(page, first_run())
    page.click("#ob-next")
    page.click("#ob-next")
    assert not [c for c in calls(page) if c[0] == "submit"]
    page.click("#ob-next")
    sent = [c for c in calls(page) if c[0] == "submit"]
    assert len(sent) == 1 and len(sent[0]) == 2  # Text only: no permission, no rehearsal.


def test_continue_with_chatgpt_and_its_states(page):
    set_view(page, first_run())
    page.get_by_role("button", name="Continue with ChatGPT").click()
    assert ["chatgpt", "sign in"] in calls(page)
    set_view(page, first_run(signing_in=True))
    assert page.is_disabled("#ob-body #chatgpt")
    set_view(page, first_run(keys={"chatgpt": True}))
    assert "Using ChatGPT plan" in page.inner_text("#ob-body")
    page.get_by_role("button", name="Manage usage").click()
    assert ["chatgpt", "usage"] in calls(page)


def test_permission_and_rehearsal_belong_to_one_task(page):
    set_view(page, base_view())
    page.click("#permission-pill")
    page.get_by_role("option", name="Files on its own").click()
    page.click("#rehearse")
    page.fill("#command", "sort it")
    page.press("#command", "Enter")
    assert ["submit", "sort it", "autopilot", True] in calls(page)
    assert page.inner_text("#permission-name") == "Asks first"
    assert page.get_attribute("#rehearse", "aria-pressed") == "false"
    page.fill("#command", "next")
    page.press("#command", "Enter")
    assert ["submit", "next"] in calls(page)


def said(text, identity, confident=True, **changes):
    final = {"id": identity, "text": text, "confident": confident, **changes}
    return base_view(voice=dict(base_view()["voice"], final=final))


def test_a_clear_command_starts_at_once_and_an_unsure_one_waits(page):
    set_view(page, base_view())
    set_view(page, said("open the weather page", 1))
    assert ["submit", "open the weather page"] in calls(page)
    set_view(page, said("delete everything", 2, confident=False))
    assert page.input_value("#command") == "delete everything"
    set_view(page, said("half a sentence and", 3, cut=True))
    assert page.input_value("#command") == "half a sentence and"
    assert len([c for c in calls(page) if c[0] == "submit"]) == 1


def test_speech_alone_never_starts_a_task_that_may_act_without_asking(page):
    set_view(page, base_view())
    page.click("#permission-pill")
    page.get_by_role("option", name="Files and isolated shell").click()
    set_view(page, said("sort my downloads", 1))
    assert not [c for c in calls(page) if c[0] == "submit"]
    assert page.input_value("#command") == "sort my downloads"


def test_speech_never_answers_an_open_card(page):
    set_view(page, base_view(running=True, approval=CARD))
    view = said("go ahead", 1)
    view.update(running=True, approval=CARD)
    set_view(page, view)
    assert not [c for c in calls(page) if c[0] in ("submit", "approve", "deny")]


def test_the_microphone_button_only_talks(page):
    set_view(page, base_view())
    page.click("#mic")
    page.keyboard.press("Control+Space")
    assert [c for c in calls(page) if c[0] != "settings"] == [["talk"], ["talk"]]


def test_an_unfinished_answer_is_shown_as_not_checked(page):
    set_view(page, base_view())
    page.fill("#command", "why")
    page.press("#command", "Enter")
    set_view(page, base_view(running=True, goal="why", writing="Because of <b>x</b>"))
    draft = page.locator(".answer[data-writing]")
    assert "<b>x</b>" in draft.inner_text()
    assert page.is_visible(".not-checked")
    set_view(page, finished("Because of y"))
    assert page.locator(".answer[data-writing]").count() == 0


RECEIPT = {
    "task_id": "t" * 32,
    "status": "completed",
    "done": [["Made <b>a.txt</b>", "On disk"]],
    "looked": "",
    "refused": [],
    "not_checked": ["The upload"],
    "can_rewind": ["workspace.create"],
    "cannot_rewind": ["Clicked “Send”"],
    "seconds": 4.2,
    "waited": 0.0,
    "tokens": "900",
    "cost": "$0.00",
    "models": [],
    "handovers": [],
    "model_calls": 2,
}


def test_the_receipt_used_here_has_exactly_the_fields_of_a_real_one():
    from dataclasses import fields

    from zoro.task.receipt import Receipt

    # ShellCore adds the task's ID (test_shell_tasks checks that side).
    assert set(RECEIPT) == {"task_id", *(f.name for f in fields(Receipt))}


def test_the_receipt_shows_proof_what_stays_and_rewinds_one_task(page):
    page.set_viewport_size({"width": 1120, "height": 740})
    view = finished("Done")
    view["result"].update(receipt=RECEIPT, rewound=None)
    view["result"]["files"] = [{"line": "Made “a.txt”.", "undoable": True}]
    set_view(page, view)
    text = page.inner_text("#receipt")
    for part in ("Made <b>a.txt</b>", "On disk", "Not checked: The upload", "Can't be undone"):
        assert part in text
    page.click("#rewind")
    assert ["rewind", "t" * 32] in calls(page)
    assert page.locator(".turn").count() == 1 and page.is_visible(".file-card button")
    view["result"]["rewound"] = {"done": ["a"], "left": []}
    set_view(page, view)
    assert page.locator("#rewind").count() == 0
    # The same answer is updated: not shown a second time, and nothing is left to undo.
    assert page.locator(".turn").count() == 1 and page.locator(".file-card button").count() == 0
    assert "Everything was taken back" in page.inner_text("#receipt")


def test_a_question_takes_the_place_of_the_message_box(page):
    set_view(page, base_view(running=True, approval=CARD))
    assert page.is_hidden("#command") and page.is_visible("#card")
    set_view(page, base_view(running=True))
    assert page.is_visible("#command") and page.is_hidden("#card")


def test_the_quick_bar_grows_for_a_question(page):
    page.set_viewport_size({"width": 720, "height": 132})
    set_view(page, base_view())
    assert page.is_visible("#command") and page.is_hidden("#view-chat")
    page.click("#expand")
    assert ["layout", "full"] in calls(page)
    before = len(calls(page))
    set_view(page, base_view(running=True, approval=CARD))
    assert ["layout", "full"] in calls(page)[before:]


@pytest.mark.parametrize("size", [(1360, 860), (1120, 740), (440, 720)])
def test_everything_can_be_reached_by_keyboard(page, size):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    set_view(page, base_view())
    seen = set()
    for _ in range(40):
        page.keyboard.press("Tab")
        seen.add(page.evaluate("document.activeElement.id"))
    wanted = {"command", "mic", "permission-pill", "rehearse", "model-pill", "send"}
    assert wanted | {"open-settings", "open-palette", "tab-chat"} <= seen


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("palette", ["zoro", "ocean", "midnight", "carbon", "own"])
def test_words_have_enough_contrast(page, scheme, palette):
    companion = dict(COMPANION, theme=scheme, palette=palette)
    colours = looks.colours(Companion(palette="own", own_accent="#7f7f7f"), None)
    look = {"background": "", "colours": colours if palette == "own" else None}
    set_view(page, base_view(companion=companion, look=look))
    ratios = page.evaluate("""() => {
      const probe = document.createElement('i');
      document.body.appendChild(probe);
      const light = (name) => {
        probe.style.color = 'var(' + name + ')';
        const rgb = getComputedStyle(probe).color.match(/[\\d.]+/g).slice(0, 3).map(Number);
        const f = rgb.map((v) => v / 255).map((v) =>
          v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
        return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2];
      };
      const ratio = (a, b) => {
        const [x, y] = [light(a), light(b)].sort((p, q) => q - p);
        return (x + 0.05) / (y + 0.05);
      };
      const out = {};
      for (const bg of ['--bg', '--surface', '--surface-2']) {
        for (const fg of ['--text', '--text-2', '--text-3', '--danger-text', '--ok-text']) {
          out[fg + ' on ' + bg] = ratio(fg, bg);
        }
      }
      out['card'] = ratio('--accent-ink', '--accent');
      out['accent text'] = ratio('--accent-text', '--bg');
      out['accent soft'] = ratio('--text', '--accent-soft');
      return out;
    }""")
    low = {k: round(v, 2) for k, v in ratios.items() if v < 4.5}
    assert not low


def test_reduced_motion_gives_a_static_pose(browser):
    context = browser.new_context(reduced_motion="reduce")
    page = context.new_page()
    open_page(page)
    set_view(page, base_view(running=True, phase="working"))
    animations = page.evaluate("() => document.getAnimations().length")
    assert animations == 0
    context.close()


def test_drop_opens_only_the_system_folder_dialog(page):
    set_view(page, base_view())
    page.evaluate(
        "() => document.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true}))"
    )
    assert ["pick_folder"] in calls(page)


# F-L2-1: a shell started with no model opens the model picker (once); a chosen model does not.


def test_no_model_chosen_opens_the_model_picker_once(page):
    from ui_harness import MODELS

    no_model = {"selected": None, "choices": MODELS["choices"]}
    set_view(page, base_view(models=no_model))
    assert page.locator("#model-menu").is_visible()
    assert page.locator("#model-menu .item").count() == len(MODELS["choices"])
    assert page.locator("#model-name").inner_text() == "Model"
    page.keyboard.press("Escape")
    page.locator("#model-menu").wait_for(state="hidden")
    assert not page.locator("#model-menu").is_visible()
    set_view(page, base_view(models=no_model))  # Later views must not reopen it.
    assert not page.locator("#model-menu").is_visible()


def test_a_chosen_model_leaves_the_picker_closed(page):
    set_view(page, base_view())
    assert not page.locator("#model-menu").is_visible()


def test_the_talk_hint_names_the_way_to_talk_on_each_system(page):
    set_view(page, base_view())
    assert page.get_attribute("#mic", "title") == (
        "Talk (Ctrl+Space here, or bind a key to `zoro-shell --voice`)"
    )
    windows = base_view(hotkeys={"main": "Ctrl+Alt+Space", "talk": "Ctrl+Alt+V"})
    del windows["platform"]
    set_view(page, windows)
    assert page.get_attribute("#mic", "title") == "Talk (hold Ctrl+Alt+V anywhere)"


def test_settings_switch_an_optional_power(page):
    set_view(page, base_view())
    page.keyboard.press("Control+,")
    page.get_by_role("group", name="Clipboard").get_by_text("On").click()
    assert ["power", "clipboard", True] in calls(page)


def test_chatgpt_effort_picker_defaults_to_balanced(page):
    choice = {
        "id": "chatgpt:fixture",
        "label": "ChatGPT",
        "status": "untested",
        "efforts": ["Fast", "Balanced", "Deep"],
    }
    set_view(page, base_view(models={"selected": None, "choices": [choice]}))
    picker = page.locator("#model-effort")
    assert picker.input_value(timeout=1000) == "Balanced"
    picker.select_option("Deep")
    page.locator("#model-menu .item").first.click()
    assert ["select_model", "chatgpt:fixture#Deep"] in calls(page)


def test_model_hint_is_scoped_to_the_signed_in_pilot_winner(page):
    choices = [
        {"id": name, "label": name, "status": "untested"}
        for name in ["chatgpt:gpt-6.2-sol", "other:gpt-6.2-sol", "chatgpt:gpt-6-luna"]
    ]
    set_view(page, base_view(models={"selected": None, "choices": choices}))
    menu = page.locator("#model-menu")
    assert menu.get_by_text("Recommended · 12/12 in Zoro’s pilot", exact=True).count() == 1
    assert "Recommended" in menu.locator(".item").first.inner_text()
    assert ["select_model", "chatgpt:gpt-6.2-sol"] not in calls(page)


def test_approval_speaks_plainly_and_keeps_exact_facts_clickable(page):
    card = dict(
        CARD,
        facts=[
            ["Tool", "workspace.organise"],
            ["Plan", "6 moves; 0 new folders"],
            ["Risk", "local_write"],
            ["What happens", "Moves files in this folder."],
        ],
        line="Move 6 files. You can undo this.",
    )
    set_view(page, base_view(running=True, approval=card))
    visible = page.locator("#card").inner_text()
    assert "workspace.organise" not in visible and "local_write" not in visible
    assert "Moves files in this folder." in visible
    page.locator("#card summary").click(timeout=1000)
    expanded = page.locator("#card").inner_text()
    assert "workspace.organise" in expanded and "local_write" in expanded
    assert "6 moves" in expanded


def test_the_activity_list_collapses_consecutive_limit_updates_across_refreshes(page):
    for seconds in [15, 6, 2]:
        page.evaluate(
            "(s) => window.__zoro.addEvent('model_rate_limited', 'Waiting ' + s + ' s')", seconds
        )
        set_view(page, base_view())
        page.wait_for_function(
            "(s) => document.querySelector('#activity').textContent.includes('Waiting '+s+' s')",
            arg=seconds,
            timeout=1500,
        )
    assert page.locator("#activity li").count() == 1
    page.evaluate("window.__zoro.addEvent('model_started','Working')")
    page.evaluate("window.__zoro.addEvent('model_rate_limited','Waiting 11 s')")
    set_view(page, base_view())
    page.wait_for_function(
        "() => document.querySelector('#activity').textContent.includes('Waiting 11 s')",
        timeout=1500,
    )
    assert page.locator("#activity li").count() == 3


def test_text_for_a_page_is_in_sight_before_details_are_opened(page):
    from zoro import approval_view
    from zoro.persona import templates
    from zoro.persona.settings import Companion
    from zoro.policy.approvals import ApprovalTarget, PendingApproval
    from zoro.policy.risk import ActionRisk
    from zoro.tools.base import ToolCall

    arguments = {"element_id": "s1e3", "text": "My notes for Monday"}
    item = PendingApproval(
        call=ToolCall(id="c" * 32, name="browser.type", arguments=arguments),
        risk=ActionRisk.EXTERNAL_WRITE,
        target=ApprovalTarget(role="textbox", name="Message", origin="https://a.example"),
    )
    real = templates.card(item, approval_view.build(item), Companion()).view()
    set_view(page, base_view(running=True, approval={**CARD, **real}))
    seen = page.locator("#card").inner_text()
    assert "My notes for Monday" in seen and "https://a.example" in seen
    assert "s1e3" not in seen and "external" not in seen
    page.locator("#card-technical summary").click()
    assert 'textbox "Message" (element s1e3)' in page.locator("#card-facts").inner_text()


def shown(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def test_a_card_reads_like_a_text_and_hides_nothing(page):
    long = 'write into edit "To": "' + "nora@mail.example, " * 12 + 'priya@mail.example"'
    first = f"1. {long}"
    details = [shown(first[:160]), shown("… " + first[160:]), shown('2. press button "Send"')]
    facts = [
        ["Window", shown("Mia's birthday, Café Zoë")],
        ["Odd", shown("two\u200bwords")],
        ["Turned", shown("abc\u202egpj.exe")],
        ["Mixed", shown("p\u0430ypal.example")],
        ["Gap", shown("a   b")],
        ["Edge", shown("name ")],
        ["Break", shown("one\ntwo")],
    ]
    card = {**CARD, "tool": "desktop.steps", "facts": facts, "details": details}
    set_view(page, base_view(running=True, approval=card))
    said = page.locator("#card-action dd").all_inner_texts()
    assert said[0] == "Mia's birthday, Café Zoë"
    assert said[1:] == [value for _, value in facts[1:]]  # Exactly as they came.
    rows = page.locator("#card-details .row").all_inner_texts()
    assert rows == [first, '2. press button "Send"']


def test_a_line_that_only_looks_like_the_rest_of_another_stays_its_own(page):
    details = [shown("short"), shown("… not the rest")]
    set_view(page, base_view(running=True, approval={**CARD, "details": details}))
    assert page.locator("#card-details .row").all_inner_texts() == ["short", "… not the rest"]


def test_staying_on_the_desktop_is_offered_once_and_never_taken(page):
    there = {"available": True, "on": False, "talking": False}
    view = base_view(pet=there, companion={**COMPANION, "widget": "ask"})
    set_view(page, view)
    page.get_by_text("Shall I stay on your desktop too?").wait_for()
    assert not [c for c in calls(page) if c[0] == "settings"]
    page.get_by_role("button", name="Yes, stay").click()
    assert ["settings", {"widget": "on"}] in calls(page)
    for changed in ({"widget": "on"}, {"widget": "off"}):
        set_view(page, base_view(pet=there, companion={**COMPANION, **changed}))
        page.locator("#offer").wait_for(state="hidden")
    set_view(page, base_view(companion={**COMPANION, "widget": "ask"}))  # No widget here.
    page.locator("#offer").wait_for(state="hidden")


def test_what_was_said_to_the_widget_is_not_the_windows(page):
    final = {"id": 1, "text": "Open notes", "confident": True, "cut": False}
    set_view(page, base_view(voice={**VOICE, "final": {**final, "elsewhere": True}}))
    page.wait_for_timeout(200)
    set_view(page, base_view(voice={**VOICE, "final": {**final, "id": 2, "elsewhere": True}}))
    page.wait_for_timeout(300)
    assert not [c for c in calls(page) if c[0] == "submit"]
