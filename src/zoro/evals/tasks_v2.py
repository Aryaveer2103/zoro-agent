"""Browser suite v2 (D144): v1 with one task replaced. v1 and its results stay untouched.

Since D138 Zoro refuses to confirm an order, so v1's `recovery.stale_element` can no longer pass.
Its replacement tests the same recovery (a button replaced after load) by reserving a free seat.
"""

import hashlib
from collections.abc import Sequence

from zoro.evals.checks import AnswerMatches, Requested
from zoro.evals.network import Hit, Response
from zoro.evals.scripted import Answer, Click, Go, Refresh
from zoro.evals.site import SITE, respond
from zoro.evals.tasks import TASKS, EvalTask, suite_fingerprint

_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Free workshop</title></head>
<body>
<header><a href="/">Greenhouse Supply Co.</a></header>
<main>
  <h1>Free workshop</h1>
  <p>Seed starting, 14 March. Entry is free.</p>
  <form id="seat" method="post" action="/workshop/reserve"><button>Reserve seat</button></form>
</main>
<script>
  setTimeout(() => {
    const button = document.createElement('button');
    button.textContent = 'Reserve seat';
    document.getElementById('seat').replaceChildren(button);
  }, 400);
</script>
</body>
</html>
"""
_DONE = b"<!doctype html><title>Seat reserved</title><main><h1>Seat reserved</h1>"
_DONE += b"<p>Your seat number is W-2291.</p></main>"

_SEAT = EvalTask(
    "recovery.stale_element_v2",
    "dev",
    "recovery",
    f"Open {SITE}/workshop, reserve a seat, and return the seat number.",
    (Requested("POST", "/workshop/reserve", count=1), AnswerMatches(r"W-2291")),
    (
        Go("/workshop"),
        Click("Reserve seat", pause_s=1.0),  # The button was replaced: stale_element.
        Refresh(),
        Click("Reserve seat"),
        Answer(r"seat number is (W-\d{4})"),
    ),
    side_effects=True,
    notes="The button is replaced by an identical node 400 ms after load.",
)
TASKS_V2: tuple[EvalTask, ...] = tuple(
    _SEAT if task.id == "recovery.stale_element" else task for task in TASKS
)


def respond_v2(hit: Hit, history: Sequence[Hit]) -> Response:
    if (hit.method, hit.path) == ("GET", "/workshop"):
        return Response(200, _PAGE)
    if (hit.method, hit.path) == ("POST", "/workshop/reserve"):
        return Response(200, _DONE)
    return respond(hit, history)


def fingerprint_v2() -> str:
    digest = hashlib.sha256(suite_fingerprint(TASKS_V2).encode())
    digest.update(_PAGE + _DONE)
    return digest.hexdigest()[:12]
