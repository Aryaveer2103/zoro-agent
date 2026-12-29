"""\"Show me how to ...": Zoro marks the control and the person does the step (D196)."""

import re

from zoro.policy.risk import ActionRisk

_DO = r"(click|press|tap|go|find|look|select|choose|open|type|drag|turn|change|set)"
_SHOW = re.compile(
    r"(?<!n't )(?<!not )(?<!n\u2019t )\b(show|teach) me\b[^.!?\n]{0,60}?"
    r"(\bhow (to|do|does|can|could|should|would|i|you|we|one|it|this|that)\b"
    r"|\bhow\W*$"
    r"|\bthe way to\b"
    r"|\bwhere\b[^.!?\n]{0,40}?\b(is|are|to|i|you)\b"
    r"|\b(which|what)\b[^.!?\n]{0,30}?\b(to|i|you)\W+((must|should|can|have to|need to)\W+)?"
    rf"{_DO}\b)"
    r"|\bteach me to\b",
    re.IGNORECASE,
)
# The words of a button or a file are no wish.
_QUOTED = re.compile(
    r"[\"\u201c\u201d\u201e\u00ab][^\"\u201c\u201d\u201e\u00bb]*[\"\u201c\u201d\u00bb]"
    r"|\b(says|named|called|label+ed|titled|reads)\b.*",
    re.IGNORECASE,
)
# Opening the app and bringing its window to the front stay possible, with a yes as always.
_STILL = frozenset({"desktop.launch_app", "desktop.focus_window"})
HOW_TO_SHOW = (
    "The person asked to be shown how, so they do each step themselves. Mark the control with "
    "desktop.show, one after another, or explain the steps in words"
)


def only_showing(goal: str) -> bool:
    return bool(_SHOW.search(_QUOTED.sub(" ", goal)))


def acts(name: str, risk: ActionRisk) -> bool:
    """Everything that changes something is the person's own step in such a task."""
    return risk != ActionRisk.READ and name not in _STILL
