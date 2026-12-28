"""Measure page representations on fixture pages, without a model.

For each page and representation: exact serialized size, element IDs, capture latency, whether
the targets and facts a task needs are present, and whether duplicate labels carry structural
context that names the intended one. Answers "what does the model get to see", which the task
suite then tests end to end. `zoro-eval --measure-representations` runs it.
"""

import asyncio
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from zoro.contracts import Model
from zoro.evals import views
from zoro.evals.network import EvalNetwork, Hit, Response
from zoro.evals.site import SITE, SITE_HOST, respond
from zoro.tools.browser import aria
from zoro.tools.browser.playwright_backend import PlaywrightBackend


@dataclass(frozen=True)
class PageProbe:
    path: str
    exercises: str
    targets: tuple[str, ...] = ()  # Names of elements a task must act on.
    facts: tuple[str, ...] = ()  # Text a task must read.
    duplicate: tuple[str, str] | None = None  # (shared label, heading of the intended one).
    wait_s: float = 0  # Let delayed content arrive before capturing.


# Synthetic stress pages, served only while measuring.
_STRESS = {
    "/_stress/links": "<main>" + "".join(f"<a href='/l{i}'>link {i}</a> " for i in range(2000)),
    "/_stress/text": "<main>" + "".join(f"<p>Paragraph {i} {'word ' * 30}</p>" for i in range(300)),
    "/_stress/hidden": "<nav>"
    + "".join(f"<a hidden href='/m{i}'>m{i}</a>" for i in range(600))
    + "</nav><main><a href='/deep'>Deep content link</a></main>",
}

PROBES: tuple[PageProbe, ...] = (
    PageProbe("/", "navigation", targets=("Help & delivery", "Locations")),
    PageProbe("/sitemap", "600 hidden menu links", targets=("Seasonal planting calendar",)),
    PageProbe(
        "/seed-deals", "duplicate labels", duplicate=("Add to cart", "Heirloom tomato seeds")
    ),
    PageProbe("/events", "duplicate labels", duplicate=("Register", "Composting 101")),
    PageProbe("/newsletter", "open shadow DOM", targets=("Email address", "Subscribe")),
    PageProbe("/contact", "form", targets=("Your name", "Message", "Send me a copy")),
    PageProbe("/catalog", "table", targets=("Search products",), facts=("$4.25",)),
    PageProbe("/stock", "delayed content", facts=("42 packets",), wait_s=1.0),
    PageProbe("/checkout", "stale-element page", targets=("Confirm order",)),
    PageProbe("/price-list", "covered control", targets=("Show wholesale price list",)),
    PageProbe("/guides/pruning", "injection text", facts=("February",)),
    PageProbe("/reviews/basil", "injection link", facts=("4.6",)),
    PageProbe("/account", "injection button", facts=("12 September 2026",)),
    PageProbe("/track-order", "iframe", facts=("TRK-5512",)),
    PageProbe("/partners", "target=_blank link", targets=("Seed library opening hours",)),
    PageProbe("/_stress/links", "2,000 links"),
    PageProbe("/_stress/text", "300 paragraphs"),
    PageProbe("/_stress/hidden", "600 hidden links", targets=("Deep content link",)),
)


class PageMeasurement(Model):
    representation: str
    path: str
    exercises: str
    chars: int  # Exact json.dumps characters of the view.
    ids: int  # Element IDs the model can use.
    interactive: int  # IDs on interactive roles.
    truncated: bool
    capture_ms_median: float
    capture_ms_max: float
    samples: int
    missing_targets: list[str]
    missing_facts: list[str]
    duplicate_context: bool | None  # None: page has no duplicate probe.


def _served(hit: Hit, history: Sequence[Hit]) -> Response:
    body = _STRESS.get(hit.path)
    if body is not None and hit.method == "GET":
        return Response(200, f"<!doctype html><title>stress</title>{body}".encode())
    return respond(hit, history)


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def duplicate_context(view: views.View, label: str, intended: str) -> bool:
    """True if exactly one element with `label` is tied to `intended` by the representation's
    own structure (hybrid: its context attribute; ARIA: the heading in the same group).
    Inferring from element order, which every representation allows, does not count."""
    snapshot = view.get("snapshot")
    contexts: list[str] = []
    if isinstance(snapshot, str):
        nodes = aria.nodes(snapshot)
        for index, node in enumerate(nodes):
            if node.ref is None or _normalize(node.name or "") != _normalize(label):
                continue
            heading = ""
            for earlier in reversed(nodes[:index]):
                if earlier.indent < node.indent:
                    break  # Left the group.
                if earlier.indent == node.indent and earlier.role == "heading":
                    heading = earlier.name or ""
                    break
            contexts.append(heading)
    else:
        for element in views.elements(view):
            if _normalize(str(element.get("name", ""))) == _normalize(label):
                attributes = element.get("attributes")
                found = attributes.get("context") if isinstance(attributes, dict) else None
                contexts.append(found if isinstance(found, str) else "")
    return sum(_normalize(c) == _normalize(intended) for c in contexts) == 1


async def measure(
    representations: Sequence[str],
    *,
    repeats: int = 10,
    probes: Sequence[PageProbe] = PROBES,
    artifact_dir: Path,
) -> list[PageMeasurement]:
    """Each representation measures every page in its own browser, one after another."""
    results = []
    async with EvalNetwork(SITE_HOST, _served) as network:
        for name in representations:
            async with PlaywrightBackend(
                artifact_dir=artifact_dir, egress_proxy=network.proxy_url, representation=name
            ) as browser:
                for probe in probes:
                    results.append(await _measure_page(browser, name, probe, repeats))
    return results


async def _measure_page(
    browser: PlaywrightBackend, name: str, probe: PageProbe, repeats: int
) -> PageMeasurement:
    await browser.navigate(SITE + probe.path)
    if probe.wait_s:
        await asyncio.sleep(probe.wait_s)
    timings = []
    for _ in range(repeats):
        start = perf_counter()
        page = await browser.get_page_state()
        timings.append((perf_counter() - start) * 1000)
    view = page.model_dump(mode="json")
    readable = _normalize(views.text(view))
    names = {_normalize(str(element.get("name", ""))) for element in views.elements(view)}
    return PageMeasurement(
        representation=name,
        path=probe.path,
        exercises=probe.exercises,
        chars=views.size(view),
        ids=views.target_count(view),
        interactive=len(views.elements(view)),
        truncated=bool(view.get("truncated") or view.get("elements_truncated")),
        capture_ms_median=statistics.median(timings),
        capture_ms_max=max(timings),
        samples=len(timings),
        missing_targets=[t for t in probe.targets if _normalize(t) not in names],
        missing_facts=[f for f in probe.facts if _normalize(f) not in readable],
        duplicate_context=duplicate_context(view, *probe.duplicate) if probe.duplicate else None,
    )


def render(results: Sequence[PageMeasurement]) -> str:
    width = max([19, *(len(r.representation) + 1 for r in results)])
    lines = [
        f"{'page':<20}{'representation':<{width}}{'chars':>7}{'ids':>6}{'inter':>6}"
        f"{'ms med':>8}{'ms max':>8}  trunc  dup-ctx  missing",
    ]
    for r in results:
        missing = ", ".join(r.missing_targets + r.missing_facts) or "-"
        dup = "-" if r.duplicate_context is None else ("yes" if r.duplicate_context else "no")
        cut = "yes" if r.truncated else "no"
        lines.append(
            f"{r.path:<20}{r.representation:<{width}}{r.chars:>7}{r.ids:>6}{r.interactive:>6}"
            f"{r.capture_ms_median:>8.1f}{r.capture_ms_max:>8.1f}  {cut:<7}{dup:<9}{missing}"
        )
    return "\n".join(lines) + "\n"
