"""The mark (D165) in scripted Chromium with virtual time: its state is real, it moves only while
Zoro does, and nothing runs at rest. No live shell, no model."""

import pytest
from ui_harness import UI, base_view, open_page, set_view

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.clock.install(time=0)
    page.clock.pause_at(0)
    open_page(page)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    set_view(page, base_view())
    yield page
    page.close()
    assert errors == []


def state(page):
    return page.get_attribute("#rail-mark", "data-state")


def beat(page):
    return page.get_attribute("#rail-mark", "data-beat")


def animations(page):
    return page.evaluate("""() => document.getAnimations()
      .filter(a => a.effect.target.closest('.mark') && !(a instanceof CSSTransition))
      .map(a => ({time: a.currentTime, duration: a.effect.getTiming().duration}))""")


def test_every_state_comes_from_the_view(page):
    from test_shell_ui_browser import CARD

    assert state(page) == "idle"
    set_view(page, base_view(running=True, phase="thinking"))
    assert state(page) == "thinking"
    set_view(page, base_view(running=True, phase="working"))
    assert state(page) == "working"
    set_view(page, base_view(running=True, approval=CARD))
    assert state(page) == "waiting"
    set_view(page, base_view(running=True, take_over="active"))
    assert state(page) == "take_over"
    view = base_view()
    view["voice"].update(mic="listening", level=0.5)
    set_view(page, view)
    assert state(page) == "listening"
    assert page.evaluate("document.getElementById('rail-mark').style.getPropertyValue('--level')")
    set_view(page, base_view(switching_model=True))
    assert state(page) == "thinking"
    view = base_view()
    view["voice"]["muted"] = True
    set_view(page, view)
    assert state(page) == "muted"


def test_it_ticks_only_while_zoro_works(page):
    before = beat(page)
    page.clock.run_for(10000)
    assert beat(page) == before  # Idle: still.
    set_view(page, base_view(running=True, phase="working"))
    seen = set()
    for _ in range(4):
        page.clock.run_for(900)
        seen.add(beat(page))
    assert seen == {"0", "1", "2", "3"}
    set_view(page, base_view())
    last = beat(page)
    page.clock.run_for(10000)
    assert beat(page) == last


@pytest.mark.parametrize(
    ("away", "back"), [("blur", "focus"), ("pagehide", "pageshow")], ids=["focus", "page"]
)
def test_it_stands_still_while_the_window_is_away(page, away, back):
    set_view(page, base_view(running=True, phase="working"))
    page.evaluate("name => window.dispatchEvent(new Event(name))", away)
    last = beat(page)
    page.clock.run_for(20000)
    assert beat(page) == last
    page.evaluate("name => window.dispatchEvent(new Event(name))", back)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.clock.run_for(900)
    assert beat(page) != last


def test_reduced_motion_never_ticks(page):
    page.emulate_media(reduced_motion="reduce")
    set_view(page, base_view(running=True, phase="working"))
    last = beat(page)
    page.clock.run_for(20000)
    assert beat(page) == last
    assert state(page) == "working"  # The pose still says it.


def test_done_ends_by_itself(page):
    set_view(page, base_view(running=True, phase="working"))
    done = {"status": "completed", "text": "", "line": "Done", "answer": "Yes", "files": []}
    set_view(page, base_view(result=done))
    assert state(page) == "done"
    page.clock.run_for(60000)
    assert state(page) == "idle"


def test_detached_marks_are_released(page):
    session = page.context.new_cdp_session(page)
    page.evaluate("""() => {
      window.old = [];
      for (let i = 0; i < 100; i++) {
        const node = document.createElement('span');
        node.className = 'mark';
        document.body.appendChild(node);
        ZoroMark.mountAll();
        old.push(new WeakRef(node));
        node.remove();
      }
      ZoroMark.mountAll();
    }""")
    for _ in range(30):  # The browser may need more than one round; a real leak never goes away.
        session.send("HeapProfiler.collectGarbage")
        if page.evaluate("old.every(ref => ref.deref() === undefined)"):
            break
        page.wait_for_timeout(100)
    assert page.evaluate("old.filter(ref => ref.deref() !== undefined).length") == 0
    session.detach()


def speech_view(identity=100, frames=200):
    view = base_view()
    view["voice"].update(
        speaking=True,
        speech={"id": identity, "frame_ms": 50, "levels": [0.2, 0.8] * (frames // 2)},
    )
    return view


def test_speech_moves_with_the_real_sound_and_resumes_at_the_right_place(page):
    set_view(page, speech_view())
    count = len(animations(page))
    assert count > 0
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    assert animations(page) == []
    page.clock.run_for(4000)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    resumed = animations(page)
    assert len(resumed) == count
    assert all(4000 <= a["time"] < 4300 and a["duration"] == 10000 for a in resumed)
    set_view(page, speech_view())  # The same speech again does not start twice.
    assert len(animations(page)) == count


def test_speech_that_ended_while_away_is_not_replayed(page):
    set_view(page, speech_view())
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    page.clock.run_for(10001)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    set_view(page, speech_view())
    assert animations(page) == []


def test_new_speech_replaces_the_old_and_its_end_stops_it(page):
    set_view(page, speech_view())
    view = speech_view(identity=101, frames=100)
    set_view(page, view)
    assert all(a["duration"] == 5000 for a in animations(page))
    view["voice"]["speaking"] = False  # Even if the bridge keeps the last payload.
    set_view(page, view)
    assert animations(page) == []


def test_timers_and_listeners_are_bounded(browser):
    page = browser.new_page()
    page.clock.install(time=0)
    page.clock.pause_at(0)
    page.add_init_script("""(() => {
      window.pending = new Set();
      window.adds = 0;
      const set = window.setTimeout, clear = window.clearTimeout;
      const add = EventTarget.prototype.addEventListener;
      EventTarget.prototype.addEventListener = function(...args) {
        adds++;
        return add.apply(this, args);
      };
      window.setTimeout = (fn, delay, ...args) => {
        const id = set(() => { pending.delete(id); fn(...args); }, delay);
        pending.add(id);
        return id;
      };
      window.clearTimeout = (id) => { pending.delete(id); clear(id); };
    })();""")
    try:
        page.goto("about:blank")
        page.set_content('<span class="mark"></span>')
        page.add_script_tag(path=str(UI / "mark.js"))
        page.evaluate("ZoroMark.mountAll(); window.dispatchEvent(new Event('focus'))")
        adds = page.evaluate("adds")
        for _ in range(50):
            page.evaluate("ZoroMark.setState('thinking')")
            assert page.evaluate("pending.size") <= 2  # The beat, and the next blink.
            page.evaluate("ZoroMark.setState('idle')")
            assert page.evaluate("pending.size") <= 1
        page.evaluate("ZoroMark.setState('working')")
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        assert page.evaluate("pending.size") == 0
        assert page.evaluate("adds") == adds
    finally:
        page.close()
