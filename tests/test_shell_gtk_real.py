"""D127 L2, real WebKitGTK window (marker linux_gui; opens a window for a few seconds).

Proves that under the shell page's exact CSP (script-src 'self', no 'unsafe-eval') the bridge
functions exist, a call reaches Python, its reply reaches the page, and the wake expression runs.
Owner command: .venv/bin/python -m pytest -m linux_gui tests/test_shell_gtk_real.py -q"""

import subprocess
import sys
import textwrap

import pytest

pytestmark = [
    pytest.mark.linux_gui,
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="WebKitGTK"),
]

CHILD = textwrap.dedent(
    r"""
    import re, sys, threading
    from pathlib import Path
    import webview
    from zoro.shell import gtk_compat, window as shellwindow

    root = Path(sys.argv[1])
    page = (Path(shellwindow.__file__).with_name("ui") / "index.html").read_text()
    csp = re.search(r'<meta http-equiv="Content-Security-Policy"[^>]*>', page).group(0)
    (root / "page.js").write_text(
        "window.zoroWake = function () { window.pywebview.api.woke(); };"
        "window.addEventListener('pywebviewready', function () {"
        "  window.pywebview.api.echo('it\\'s \\\\ fine').then(function (v) {"
        "    window.pywebview.api.done(v); });"
        "});"
    )
    head = csp + '<script src="page.js"></script>'
    html = "<!doctype html><html><head>" + head + "</head><body></body></html>"
    (root / "index.html").write_text(html)
    seen = {}
    finished = threading.Event()

    def echo(text): return "echo:" + text
    def done(value):
        seen["reply"] = value
    def woke():
        seen["woke"] = True
        finished.set()

    gtk_compat.install()
    win = webview.create_window("probe", (root / "index.html").as_uri(), hidden=False)
    gtk_compat.attach(win, shellwindow.WAKE)
    win.expose(echo, done, woke)

    def drive():
        try:
            win.events.loaded.wait(20)
            for _ in range(100):
                if "reply" in seen: break
                threading.Event().wait(0.1)
            win.evaluate_js(shellwindow.WAKE)
            finished.wait(10)
        finally:
            win.destroy()  # A failure ends the probe quickly instead of hanging.

    threading.Thread(target=drive, daemon=True).start()
    webview.start(gui="gtk", private_mode=True, http_server=False)
    print("RESULT", seen.get("reply"), seen.get("woke"))
    """
)


def test_bridge_and_wake_work_under_the_shell_csp(tmp_path):
    done = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path)], capture_output=True, text=True, timeout=60
    )
    assert "EvalError" not in done.stderr, done.stderr[-2000:]
    assert "RESULT echo:it's \\ fine True" in done.stdout, (done.stdout, done.stderr[-2000:])
