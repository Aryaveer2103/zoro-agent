from urllib.parse import urlsplit

from pydantic import Field

from zoro.contracts import Model
from zoro.tools.base import ToolError


def validate_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or any(ord(c) < 32 for c in url)
            or "\\" in url
        ):
            raise ValueError
        if parts.port == 0:
            raise ValueError
    except ValueError as exc:
        raise ToolError("invalid_url", "Use an HTTP(S) URL without embedded credentials") from exc
    return url


class InteractiveElement(Model):
    id: str
    role: str = Field(max_length=64)
    name: str = Field(max_length=160)
    attributes: dict[str, str] = Field(default_factory=dict)


class PageView(Model):
    """What a browser tool shows the model about the current page. Each representation
    (see `representations.py`) returns one concrete subclass; the runtime never inspects it."""

    url: str
    title: str


class PageState(PageView):
    """dom-snapshot-v2/-v1 and hybrid-context-v1: main text plus a flat list of visible elements."""

    text: str = Field(max_length=6000)
    elements: list[InteractiveElement] = Field(default_factory=list, max_length=60)
    text_truncated: bool = False
    elements_truncated: bool = False
    # Only when there is more than one tab / something to say, so ordinary views stay small.
    tabs: list[str] = Field(default_factory=list, max_length=8, exclude_if=lambda v: not v)
    notice: str | None = Field(default=None, max_length=300, exclude_if=lambda v: v is None)


class ScrolledPageState(PageState):
    """After browser.scroll: also the text now in the window."""

    view_text: str = Field(max_length=3000)
    more_above: bool
    more_below: bool


class DownloadResult(Model):
    path: str
    bytes: int
    sha256: str


class AriaPageState(PageView):
    """aria-snapshot-v1: Playwright's AI-mode accessibility snapshot, redacted and bounded.

    Page text and structure share one YAML string. `[ref=...]` values are element IDs.
    """

    snapshot: str = Field(max_length=8000)
    truncated: bool = False


class SelectedPageState(PageState):
    """Successful select result only; ordinary DOM snapshots do not include this field."""

    selected: str = Field(min_length=1, max_length=160)


class SelectedAriaPageState(AriaPageState):
    """Successful select result only, preserving the comparison snapshot."""

    selected: str = Field(min_length=1, max_length=160)
