"""D127 L2: pywebview's bridge without string evaluation, for WebKitGTK.

pywebview builds each exposed bridge function in the page with `new Function(params, body)`.
Edge WebView2 runs it; WebKitGTK correctly applies the page's Content Security Policy
(`script-src 'self'`, no 'unsafe-eval') and refuses, so no bridge function would exist. The page's
policy is not weakened. Instead, on Linux only, that one construction in pywebview's api.js is
replaced before injection by an equivalent closure (same name capture, same promise, same
callback). If pywebview's text is not exactly the reviewed one (a different pywebview), the window
refuses to start rather than run without its bridge.

pywebview also wraps every `Window.evaluate_js` script in `eval("...")`. Two scripts matter to
Zoro: the constant wake expression and pywebview's own delivery of a bridge call's return value.
`attach` runs exactly those two shapes as-is (a user-agent evaluation, not an in-page eval; the
same text eval would have parsed); any other script goes to pywebview unchanged.
"""

import re
from typing import Any

ORIGINAL = """      nestedObject[functionName] = new Function(
        sanitize_params(params),
        funcBody
      );"""

REPLACEMENT = """      nestedObject[functionName] = (function (name) {
        return function () {
          var __id = (Math.random() + '').substring(2);
          var promise = new Promise(function (resolve, reject) {
            window.pywebview._checkValue(name, resolve, reject, __id);
          });
          window.pywebview._jsApiCallback(name, Array.prototype.slice.call(arguments), __id);
          return promise;
        };
      })(funcName);"""


class BridgeUnavailable(RuntimeError):
    """pywebview's api.js is not the reviewed text; the window does not start."""


def without_eval(js_code: str) -> str:
    if js_code.count(ORIGINAL) != 1 or "funcBody" not in js_code:
        raise BridgeUnavailable("pywebview's bridge script changed; the Linux window refuses")
    return js_code.replace(ORIGINAL, REPLACEMENT)


def install() -> None:
    """Wrap webview.util.load_js_files once (inject_pywebview reads it as a module global)."""
    from webview import util

    original: Any = util.load_js_files
    if getattr(original, "_zoro_without_eval", False):
        return

    def load_js_files(window: Any, platform: str) -> tuple[str, str]:
        js_code, finish = original(window, platform)
        return without_eval(js_code), finish

    load_js_files._zoro_without_eval = True  # type: ignore[attr-defined]
    setattr(util, "load_js_files", load_js_files)  # noqa: B010 - typed differently by pywebview


# pywebview's reply line (util.js_bridge_call): a fixed callback lookup applied to an object with a
# single-quoted, escaped JSON string. Only this exact shape bypasses the eval wrapper.
_DELIVERY = re.compile(
    r'window\.pywebview\._returnValuesCallbacks\["[A-Za-z0-9_.]{1,200}"\]\["[0-9]{1,40}"\]'
    r"\(\{(?:isError: true, )?value: '(?:[^'\\\n]|\\.)*'\}\)"
)


def attach(window: Any, wake: str) -> None:
    original = window.evaluate_js

    def evaluate_js(script: str, callback: Any = None) -> Any:
        if callback is None and (script == wake or _DELIVERY.fullmatch(script)):
            return window.run_js(script)
        return original(script, callback)

    window.evaluate_js = evaluate_js
