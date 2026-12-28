"""A fake browser whose element IDs change on every snapshot, for skill-replay tests.

It implements the BrowserBackend methods the real tools call, so a replay goes through the real
runtime, ToolRegistry and PolicyEngine. A click on an ID that is not in the *latest* snapshot is
refused, as the real backend refuses a stale reference.
"""

from zoro.tools.base import ToolError
from zoro.tools.browser.page_state import InteractiveElement, PageState

CART = "https://shop.example.com/cart"
DONE = "https://shop.example.com/done"


class FakeBrowser:
    def __init__(self, pages=None, transitions=None):
        # pages: url -> [(role, name), ...]; transitions: (url, element name) -> next url.
        self.pages = pages if pages is not None else default_pages()
        self.transitions = (
            transitions
            if transitions is not None
            else {
                (CART, "Send order"): DONE,
            }
        )
        self.url = None
        self.snapshots = 0
        self.current: dict[str, tuple[str, str]] = {}
        self.log: list[tuple[str, ...]] = []

    def _view(self) -> PageState:
        self.snapshots += 1
        self.current = {}
        elements = []
        for index, (role, name) in enumerate(self.pages.get(self.url, [])):
            element_id = f"s{self.snapshots}e{index}"
            self.current[element_id] = (role, name)
            elements.append(InteractiveElement(id=element_id, role=role, name=name))
        return PageState(url=self.url or "", title="Shop", text="page text", elements=elements)

    def _find(self, element_id: str) -> tuple[str, str]:
        if element_id not in self.current:
            raise ToolError("stale_element", "That element ID is not in the latest snapshot")
        return self.current[element_id]

    async def navigate(self, url: str) -> PageState:
        if url not in self.pages:
            raise ToolError("navigation_failed", "No such page")
        self.log.append(("navigate", url))
        self.url = url
        return self._view()

    async def get_page_state(self) -> PageState:
        self.log.append(("state",))
        return self._view()

    async def click(self, element_id: str) -> PageState:
        role, name = self._find(element_id)
        self.log.append(("click", name))
        nxt = self.transitions.get((self.url, name))
        if nxt is not None:
            self.url = nxt
        return self._view()

    async def type(self, element_id: str, text: str) -> PageState:
        role, name = self._find(element_id)
        self.log.append(("type", name, text))
        return self._view()

    async def select(self, element_id: str, label: str) -> PageState:
        role, name = self._find(element_id)
        self.log.append(("select", name, label))
        return self._view()

    async def wait_for_text(self, text: str, *, gone: bool, timeout_s: float) -> PageState:
        self.log.append(("wait", text))
        return self._view()

    async def extract_text(self) -> str:
        self.log.append(("text",))
        return "page text"

    async def screenshot(self) -> str:
        return "shot.png"

    # Test controls.

    def acted(self) -> list[tuple[str, ...]]:
        return [entry for entry in self.log if entry[0] in {"click", "type", "select"}]


def default_pages():
    return {
        CART: [
            ("button", "Add to cart"),
            ("textbox", "Gift note"),
            ("button", "Send order"),
        ],
        DONE: [("link", "Back to shop")],
    }
