"""An opt-in, one-document demonstration. Only fixed action codes cross the CDP binding."""

import json
from contextlib import suppress
from typing import Any, Self

from playwright.async_api import CDPSession, Error, Page

from zoro.memory import privacy, skills
from zoro.memory.errors import MemoryRefused

# Never accept arbitrary page text as a name. A site could echo an earlier input anywhere.
_FIELDS = ("Search", "Filter", "City", "Topic", "Query")
_BUTTONS = ("Filter", "Search", "Sort", "Help", "Show more", "Next", "Previous", "Expand")
_REFUSAL = (
    "I stopped teaching. Use one page with simple filters or search. Avoid sign-in and shopping."
)
_LISTEN = """
(() => {
  const fields = FIELDS, buttons = BUTTONS;
  let last = null;
  function record(e) {
    if (!e.isTrusted) return;
    const t = e.target;
    if (document.querySelector('iframe, input[type=password], [autocomplete^="cc-"]') ||
        /checkout|purchase|payment|password|credit card|place order|buy now/i.test(
          location.pathname + " " + document.body.innerText) ||
        !t.isConnected || t.getRootNode() !== document) return stop();
    if (t instanceof HTMLInputElement && ['text', 'search'].includes(t.type) &&
        !t.form && !t.hasAttribute('list') && !t.autocomplete && !t.hasAttribute('role')) {
      if (e.type === 'click') { last = null; return; }
      const i = fields.indexOf(t.getAttribute('aria-label'));
      if (i < 0) return stop();
      if (last !== t) teachAction('t' + i);
      last = t;
      return;
    }
    const b = t.closest('button');
    if (e.type !== 'click' || !b || b.form || b.hasAttribute('role') ||
        b.hasAttribute('aria-label') || b.hasAttribute('aria-labelledby')) return stop();
    const i = buttons.indexOf(b.innerText.trim());
    if (i < 0) return stop();
    last = null;
    teachAction('b' + i);
  }
  function stop() { teachAction('stop'); }
  for (const name of ['click','input']) addEventListener(name, record, true);
  addEventListener('pagehide', stop, true);
  globalThis.endLesson = () => {
    for (const name of ['click','input']) removeEventListener(name, record, true);
    removeEventListener('pagehide', stop, true);
    delete globalThis.endLesson;
  };
})()
"""


class Demonstration:
    def __init__(self, session: CDPSession, context: int, origin: str):
        self.session = session
        self.context = context
        self.origin = origin
        self.page: Page | None = None
        self.actions: list[str] = []
        self.blocked = False

    @classmethod
    async def start(cls, page: Page) -> Self:
        if len(page.context.pages) != 1:
            raise MemoryRefused(_REFUSAL)
        session = await page.context.new_cdp_session(page)
        try:
            tree = await session.send("Page.getFrameTree")
            world = await session.send(
                "Page.createIsolatedWorld",
                {"frameId": tree["frameTree"]["frame"]["id"], "worldName": "zoro-teach"},
            )
            context = world["executionContextId"]
            await session.send(
                "Runtime.addBinding", {"name": "teachAction", "executionContextId": context}
            )
            script = _LISTEN.replace("FIELDS", json.dumps(_FIELDS)).replace(
                "BUTTONS", json.dumps(_BUTTONS)
            )
            result = await session.send(
                "Runtime.evaluate",
                {
                    "contextId": context,
                    "expression": """(() => {
                  if (!['http:', 'https:'].includes(location.protocol) || location.pathname !== '/'
                    || location.username || location.password) return '';
                  """
                    + script
                    + ";return location.origin + '/';})()",
                    "returnByValue": True,
                },
            )
            origin = result["result"].get("value")
            if not origin or privacy.safe_url(origin) != origin or len(origin) > 200:
                raise MemoryRefused(_REFUSAL)
            demo = cls(session, context, origin)
            session.on("Runtime.bindingCalled", demo.receive)
            demo.page = page
            page.context.on("page", demo.reject_tab)
            return demo
        except BaseException:
            with suppress(Error):
                await session.detach()
            raise

    def reject_tab(self, page: Page) -> None:
        self.blocked = True
        self.actions.clear()

    def receive(self, event: dict[str, Any]) -> None:
        if (
            self.blocked
            or event["executionContextId"] != self.context
            or event["name"] != "teachAction"
        ):
            return
        code = event["payload"]
        if (
            code
            not in {
                *(f"t{i}" for i in range(len(_FIELDS))),
                *(f"b{i}" for i in range(len(_BUTTONS))),
            }
            or len(self.actions) >= skills.MAX_STEPS
        ):
            self.blocked = True
            self.actions.clear()
            return
        self.actions.append(code)

    async def finish(self) -> skills.SkillDraft:
        try:
            result = await self.session.send(
                "Runtime.evaluate",
                {
                    "contextId": self.context,
                    "expression": "endLesson(); location.pathname=='/' ? location.origin+'/' : ''",
                    "returnByValue": True,
                },
            )
            if result["result"].get("value") != self.origin:
                self.blocked = True
        except Error:
            self.blocked = True
        finally:
            if self.page is not None:
                self.page.context.remove_listener("page", self.reject_tab)
            with suppress(Error):
                await self.session.detach()
        if self.blocked or not self.actions:
            raise MemoryRefused(_REFUSAL)
        steps = []
        params: list[skills.Param] = []
        for code in self.actions:
            i = int(code[1:])
            if code.startswith("t"):
                if len(params) >= skills.MAX_PARAMS:
                    raise MemoryRefused(_REFUSAL)
                name = f"text_{len(params) + 1}"
                params.append(skills.Param(name=name, description=f"Text for {_FIELDS[i]}"))
                steps.append(
                    skills.Step(
                        tool="browser.type",
                        args={"text": "{" + name + "}"},
                        target=skills.Target(role="textbox", name=_FIELDS[i]),
                        expect_url=self.origin,
                    )
                )
            else:
                steps.append(
                    skills.Step(
                        tool="browser.click",
                        target=skills.Target(role="button", name=_BUTTONS[i]),
                        expect_url=self.origin,
                    )
                )
        plan = skills.SkillPlan(params=params, steps=steps)
        if privacy.forbidden_reason(skills.canonical(plan)):
            raise MemoryRefused(_REFUSAL)
        return skills.SkillDraft(
            name="My browser steps",
            description="",
            plan=plan,
            source_run_id=None,
            tools=tuple(skills.tools_of(plan)),
            summary=tuple(skills.step_line(i, s, limit=None) for i, s in enumerate(steps, 1)),
        )
