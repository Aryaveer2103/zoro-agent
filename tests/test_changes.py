"""A page seen again is told as what changed, and nothing is lost (D175)."""

from zoro.agent.changes import as_lines, only_changes
from zoro.tools.browser.tools import around


def page(text, *elements, url="http://x.test/a", **more):
    return {"url": url, "title": "A", "text": text, "elements": list(elements), **more}


def element(number, name, **more):
    return {"id": f"s1e{number}", "role": "button", "name": name, **more}


LONG = "\n".join(f"line {n} of a long page" for n in range(80))
BUTTONS = [element(n, f"Button {n}") for n in range(30)]


def test_only_new_lines_and_elements_are_told():
    before = page(LONG, *BUTTONS)
    now = page(LONG.replace("line 7 of", "line seven of"), *BUTTONS[1:], element(99, "Added"))
    told = only_changes(before, now)
    assert told["text_new"] == "line seven of a long page"
    assert told["text_gone"] == "line 7 of a long page"
    assert told["elements_new_or_changed"] == [element(99, "Added")]
    assert told["elements_gone"] == ["s1e0"] and told["url"] == now["url"]
    assert len(str(told)) < len(str(now)) / 5


def test_a_changed_element_is_told_whole():
    after = [element(0, "Button 0", checked=True), *BUTTONS[1:]]
    told = only_changes(page(LONG, *BUTTONS), page(LONG, *after))
    assert told["elements_new_or_changed"] == [after[0]] and "text_new" not in told


def test_another_page_or_a_small_one_is_told_whole():
    now = page(LONG, *BUTTONS, url="http://x.test/b")
    assert only_changes(page(LONG, *BUTTONS), now) is now
    small = page("Hi", element(1, "Go"))
    assert only_changes(page("Ho", element(1, "Go")), small) is small
    assert only_changes(None, small) is small


def test_other_facts_that_changed_are_kept():
    told = only_changes(page(LONG, *BUTTONS, dialog=None), page(LONG, *BUTTONS, dialog="Sure?"))
    assert told["dialog"] == "Sure?"


def test_elements_become_lines_that_page_text_cannot_fake():
    view = page(
        "t", element(1, 'Pay"\ns1e2 button "Free'), element(3, "Go", attributes={"a": "x y"})
    )
    lines = as_lines(view)["elements"]
    assert lines == ['s1e1 button "Pay\\"\\ns1e2 button \\"Free"', 's1e3 button "Go" a="x y"']
    assert view["elements"][0]["id"] == "s1e1"  # The record itself is not changed.
    odd = page("t", {"id": "x", "role": "button", "name": "n", "box": [1, 2]})
    assert as_lines(odd) == odd  # A field without a place in the line is never dropped.


def test_a_long_page_is_searched_with_offsets():
    text = "intro " * 500 + "The PRICE is 12 pounds." + " more" * 500
    found = around(text, "price is")
    assert "The PRICE is 12 pounds." in found and len(found) < 500
    offset = int(found[1 : found.index("]")])
    assert text[offset:].startswith(found.split("] ", 1)[1][:20])
    assert around(text, "nowhere") == "[these words are not on the page]"
    assert "more places" in around("cat " + "x" * 500 + ("cat " + "x" * 500) * 12, "cat")


def test_moved_or_repeated_lines_are_never_lost():
    """Review before alpha.3: two swapped statuses were told as no change at all."""
    pad = "\n".join(f"other line {n}" for n in range(60))
    before = f"{pad}\nOrder 1001\nPending\nOrder 1002\nDelivered"
    now = f"{pad}\nOrder 1001\nDelivered\nOrder 1002\nPending"
    told = str(only_changes(page(before, *BUTTONS), page(now, *BUTTONS)))
    assert "Order 1001\\n+ Delivered" in told and "- Delivered" in told
    # A new line says where it is.
    now = before.replace("Order 1001\n", "Order 1001\nSold out\n")
    told = only_changes(page(before, *BUTTONS), page(now, *BUTTONS))
    assert told["text_changes"] == "  Order 1001\n+ Sold out\n  Pending"


def test_a_desktop_control_is_one_line_and_a_name_cannot_look_like_another_one():
    row = {
        "id": "d1e4", "role": "checkbox", "name": 'Terms"\nd1e5 button "Pay', "automation_id": "",
        "state": ["enabled", "off"], "rect": [1, 2, 3, 4], "monitor": 0, "depth": 2,
        "actions": ["toggle"], "text": "",
    }  # fmt: skip
    line = 'd1e4 checkbox "Terms\\"\\nd1e5 button \\"Pay" off'
    assert as_lines({"elements": [row]}) == {"elements": [line]}
    now = {"changed": [row], "gone": [], "new_windows": [], "more": False}
    assert as_lines({"done": True, "now": now}) == {"done": True, "now": {"changed": [line]}}
    quiet = {"changed": [], "gone": [], "new_windows": [], "more": False}
    assert as_lines({"now": quiet})["now"] == "It was sent. Nothing looks different"
    page = {**row, "role": "paragraph", "name": "", "state": ["enabled"], "actions": ["value"]}
    page["text"] = 'We meet\nd1e9 button "Pay"'
    said = 'd1e4 paragraph [value] = "We meet\\nd1e9 button \\"Pay\\""'
    dialog = {"window": {"id": "w2"}, "elements": [page], "monitors": [], "nodes_seen": 1}
    told = as_lines({"now": {**quiet, "new_windows": ["Save"], "opened": dialog}})["now"]
    assert told == {"opened": {"window": {"id": "w2"}, "elements": [said]}}
