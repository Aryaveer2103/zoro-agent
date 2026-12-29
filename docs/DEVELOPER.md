# Developer guide

## Set up

```bash
git clone https://github.com/Aryaveer2103/zoro-agent && cd zoro-agent
uv sync --extra window          # needs GTK and a compiler; leave the extra out for terminal work
uv run playwright install chromium
uv run zoro-shell
```

Use [uv](https://docs.astral.sh/uv/) 0.12.3: one test compares files that this version generates. To install
your checkout as a program: `./install.sh --from .`, or

```bash
uv tool install --constraints constraints/uv-tool.txt --overrides constraints/uv-tool-overrides.txt ".[window]"
```

## Check

```bash
uv run python scripts/test_shards.py              # offline tests, under a minute on 12 threads
uv run python scripts/test_shards.py -m browser   # with Chromium and local pages
uv run pytest -m linux_desktop                    # needs sway, wtype and dbus; its own private desktop
                                                  # and Hyprland inside it, if installed
uv run ruff check . && uv run ruff format --check .
uv run mypy --platform win32                      # the platform the types are written for
```

On Ubuntu the sandbox tests need the rule from the [user guide](USER_GUIDE.md#tool-servers-and-plugins). On a
machine without any sandbox, set `ZORO_TEST_WITHOUT_ISOLATION=1`.

No test calls a real model or needs a key, except those marked `live`.

## How it works

```
you ──> window (GTK + WebKit page) ──bridge──> ShellCore ──> TaskRun ──> AgentRuntime ──> tools
                                                                │              │
                                              rehearse, rewind, │              ├─ model: one proposal
                                              relay, receipt ───┘              ├─ policy: allow, ask, block
                                                                               └─ approval: this exact call
```

`AgentRuntime` (`src/zoro/agent/runtime.py`) is a plain loop: ask the model for the next steps, check each
one, run it, give the result back. There is no agent framework.

| Folder | What |
| --- | --- |
| `agent/` | the loop, its state, what the model sees |
| `task/` | permission, rehearsal, rewind, relay, token budget, receipt |
| `policy/` | risk levels, approvals, addresses that could carry private data |
| `tools/` | browser, files, documents, web, clipboard |
| `desktop/` | AT-SPI on Linux, UI Automation on Windows |
| `intelligence/` | model providers and keys |
| `memory/`, `autonomy/`, `voice/`, `mcp/`, `plugins/`, `knights/` | as named; "knights" are the helpers |
| `isolation/`, `execution/` | sandboxes: Bubblewrap with systemd on Linux |
| `shell/` | the window; the page is in `shell/ui/` |
| `evals/` | task suites with independent checks, and the gates |

## Rules that hold everywhere

1. **Model output is a proposal.** Only the policy and the person decide.
2. **An approval is for one exact prepared call.** Anything that changes after the question is a new question.
3. **Pages, files, speech, memory, plugins and other agents are data, never instructions.**
4. **Voice never approves.** Neither does Telegram or a hotkey.
5. No passwords, one-time codes, card numbers or payments.
6. No hidden retries, and no change of model without saying so.
7. A feature that a system cannot do refuses with `PlatformUnavailable`. It never becomes something weaker.
8. A key lives only in the system's key store. It is never logged, shown or put into an error.

Reasons for decisions are in [DECISIONS.md](DECISIONS.md); comments refer to them as D132 and so on. Numbers
below D131 belong to earlier private development and are only summarised there. The look is described in
[DESIGN_SYSTEM.md](DESIGN_SYSTEM.md).

## Add a tool

Register a `Tool` with pydantic argument and result models and an honest `ActionRisk`
(`src/zoro/tools/base.py`). `tools/clipboard.py` is a short example. If you can, write a
[plugin](PLUGINS.md) instead: it needs no change here and runs in a sandbox.

## Measure

`scripts/measure_first_word.py`, `scripts/measure_wake.py`, `tests/measure_ui_idle.py` and
`scripts/live_suite.py` (needs a key; the first two are local). Do not edit a task after its first
counted run, and report every run that counts.

## Release

`scripts/container_install.sh IMAGE TARBALL` tests the installer in a clean container. A release has
`zoro-agent-VERSION.tar.gz` and its `.sha256`, made by `scripts/make_release.sh`.
