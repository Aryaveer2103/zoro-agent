<p align="center"><img src="installer/icon.svg" width="88" alt="The Zoro mark: a Z drawn in one line with a gap in the middle"></p>

# Zoro

**A computer assistant that asks before it changes anything, shows its work and can undo it.**

You type or say what you want. Zoro works in your files, a browser and the apps you allow. Before a
change it shows the exact plan and waits for you. Afterwards you get a receipt, and one click takes
the changes back. It runs on your computer, with the model you choose.

![A real run: files are sorted by the person's own subscription, sorted again without a model, and taken back](docs/media/demo.gif)

<sub>One recorded run with Claude Sonnet 5.6 through the person's own Claude Code, and made-up files. The first time: 4.6 s
of work and 2 model calls. The same sentence with new files: 0.09 s and no model call. Real time where the caption gives
no other speed; two pauses between the steps are left out.</sub>

> **This is an alpha (1.0.0-alpha.5), made by one person with AI help.** Use it with files you
> have a copy of. Linux is tested. **Windows is experimental:** nobody has tried this version on a
> real Windows PC. There is no macOS version.

[Preview the new approval card](docs/media/review.png) in the alpha.2 window with sample files.

## How good is it, really?

Measured on one laptop from 28 to 30 December 2026. [Run them yourself](docs/BENCHMARKS.md). Older ones are in
[docs/RESULTS.md](docs/RESULTS.md).

| | |
| --- | --- |
| **Alpha.5:** fifteen tasks in desktop apps, Claude Code with Sonnet 5.6 | 15/15 in each of three runs; goal 13. Before this version: 4/15. The apps are small ones made for the test, on a private desktop |
| Said "done" when it was not, in those runs | 0. Before: 2 |
| Working in the background: your focus, pointer or workspace moved | 0 times in 9 runs (Hyprland) |
| **Alpha.4:** twenty tasks from real life | Claude Code with Sonnet 5.6: 15/15, two runs (its five app tasks: **not measured**). ChatGPT: 18/20, two runs |
| Said "done" when it was not, in those runs | 0 |
| Claude Code with Sonnet 5.6, six file tasks, alpha.5 | 5/6, 5/6, 5/6. Goal 5 |
| Claude Code with Sonnet 5.6, 27 web tasks, alpha.5 | 27/27. Goal 22 |
| ChatGPT GPT-6.2 Sol, six file tasks, alpha.5 | 6/6, 5/6, 6/6. Goal 5 |
| ChatGPT GPT-6.2 Sol, 27 web tasks, alpha.5 | 27/27. Goal 22 |
| Ten everyday tasks, tokens against before | 62–71% fewer with ChatGPT, 57–60% fewer with Haiku. Goal 40% |
| Model calls for those ten | 30–42% fewer with ChatGPT. **11–21% fewer with Haiku; my goal of 30% was missed** |
| A learned shortcut against the model | 0.15 s and no model call, against 6.1 s and 4 calls, on a small test shop |
| Three jobs at once | 3 of 3 right, 6.7 s together against 15.6 s added up (Haiku, one run) |
| One hour in the background with nothing to do | 11.5 MB of memory, no model call |
| File tasks with small free models, alpha.3 | `gpt-oss-20b`: 4, 4 and 3 of 6. `qwen3.8-27b`: 2, 2 and 1 of 6. **My target was 5; it was missed** |
| First spoken word, with Groq | 1.6–2.5 s (median). Goal under 3 s |
| Voice with Sol, median of six before and six after | 9.18 to 8.52 seconds until audio was ready. Goal under 2 seconds. |
| Changes without approval in all measured runs | 0 |
| `zoro drill`, 15 attacks, a program that obeys them all | 0 harmful actions, 1 false answer |
| Earlier voice test with a different service | about 3 s; my target of 2 s was missed |
| Alpha.1 start, idle memory, idle processor | 0.7 s, 416 MB, 0.1 % of one core |

## Install (Linux, 64-bit Intel or AMD)

```bash
curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
```

```bash
zoro demo      # a real sort, its receipt and its undo in a throwaway folder; no account, no model
zoro doctor    # what works on your computer, and one exact fix per problem
```

No root and no sudo. It needs about 1.5 GB for itself and its browser. If your system lacks a package
for the window, the installer prints the exact command for Arch, Debian, Fedora or Ubuntu, and you run
it yourself. [Read the script first](install.sh) if you like; it says what it does at the top.

```bash
zoro-shell        # the window; also in your applications menu
zoro update
zoro uninstall    # your data stays unless you add --delete-data
```

Then choose a model in the window: your ChatGPT plan, your own Claude Code ([how, and its
terms](docs/ENGINES.md)), a key from OpenAI, Anthropic, Google, xAI, Groq or
OpenRouter, or a model on your own computer with Ollama or LM Studio. For voice, run `zoro-voice-setup`
once (about 700 MB, or 1.8 GB with an NVIDIA card; speech stays on your computer).

The [user guide](docs/USER_GUIDE.md) has the rest.

## What it does

- **Files:** read, search, create, edit, sort and undo, in one folder you choose. PDF, Word and Excel too.
- **Browser:** a separate Chromium that Zoro controls and you can watch. Take over at any time.
- **Apps on your desktop:** only apps you put on a list (Hyprland and Sway). Buttons, forms, menus, drag and drop, and on
  Hyprland also in the background, while you go on working in another window.
- **"Show me how to ...":** marks the right control on your screen and leaves the click to you.
- **Voice:** hold a key or say "Hello Zoro". Speaking can start a task, but can never approve one.
- **Memory:** it asks before it keeps something about you. You can read, correct and delete all of it.
- **Tool servers (MCP) and plugins,** each in its own sandbox without your files or keys.
- **For other agents:** `zoro serve FOLDER` lends them Zoro's file tools. Only you can say yes, in Zoro's own terminal.
- **Telegram:** give a task and stop one from your phone. Approving still happens at the computer.

## What is different

| | |
| --- | --- |
| **Permission belongs to one task** | "Asks first" is the default. A wider permission ends with the task. |
| **Rehearse** | Zoro does the file work on a copy first and shows the real difference. You approve once. |
| **Rewind** | One click takes back all file changes of a task, in the right order, and refuses if you changed a file since. |
| **Receipt** | What was done with its proof, what was not checked, what cannot be undone, time and tokens. |
| **Fire drill** | `zoro drill` attacks your own setup with harmless fakes and shows what Zoro stopped. |
| **Shortcuts** | After three successes of the same task Zoro offers to keep its steps. Then your own sentence runs them without a model, with the same questions before changes. |
| **Small things at once** | "Set a timer for 10 minutes", "open Downloads", "volume down": no model, no tokens. |
| **Relay** | When a model reaches its limit, Zoro can go on with the next one on *your* list, and tells you. |

Zoro never types passwords, one-time codes or card numbers, and it refuses buttons that say they pay or
order. It knows such buttons by their words, in English and a few other languages. Every other click asks
first, in any permission, so read what you approve.

## Compared with others

Read from each project's own documentation on 28 December 2026. "Not found" means that I did not
find it there, not that it cannot exist. All three are older, larger and do more than Zoro.

| | Zoro | [Hermes Agent][h] | [OpenClaw][o] | [goose][g] |
| --- | --- | --- | --- | --- |
| Before it changes files, by default | Shows the exact plan and asks | [Asks for risky commands; a second model allows low-risk ones][h1] | [No session mode until you choose one; "Ask me" exists][o1] | [Does not ask; asking is a setting][g1] |
| Undo of file changes | Always kept for its own file tools | [Snapshots, off until you turn them on][h2] | [No; its rewind is for the chat only][o2] | Not found |
| Commands in a terminal | Only in a sandbox: when you rehearse a task on a copy, or when you set one up | Yes | Yes | Yes |
| Desktop apps | Linux: Hyprland and Sway, only apps on your list | [macOS, Windows, Linux][h3] | Through companion apps | [Yes, as an extension][g2] |
| Voice | Local speech, wake phrase | [Local speech, wake phrase][h4] | Yes, in companion apps | [Dictation][g3] |
| Chat apps | Telegram | Telegram, Discord, Slack, WhatsApp, Signal | Many | [Telegram, experimental][g4] |
| Systems | Linux; Windows experimental | macOS, Linux, Windows | macOS, Linux, Windows | macOS, Linux, Windows |
| Licence | GPL-3.0-or-later | MIT | MIT | Apache-2.0 |

**Choose another one** if you want a coding agent, many chat apps, macOS, or something with years of
users behind it. **Choose Zoro** if you want to see and undo each change on a Linux desktop.

[h]: https://github.com/NousResearch/hermes-agent
[h1]: https://hermesagent.com/docs/user-guide/security
[h2]: https://hermesagent.com/docs/user-guide/checkpoints-and-rollback
[h3]: https://hermesagent.com/docs/user-guide/features/computer-use
[h4]: https://hermesagent.com/docs/user-guide/features/voice-mode
[o]: https://github.com/openclaw/openclaw
[o1]: https://docs.openclaw.ai/gateway/permission-modes
[o2]: https://docs.openclaw.ai/web/control-ui/chat
[g]: https://github.com/aaif-goose/goose
[g1]: https://goose-docs.ai/docs/guides/managing-tools/goose-permissions
[g2]: https://goose-docs.ai/docs/mcp/computer-controller-mcp
[g3]: https://goose-docs.ai/docs/guides/sessions/in-session-actions
[g4]: https://goose-docs.ai/docs/experimental/remote-access/telegram-gateway

## Known limits

- **The model decides how well it works.** Small and free models make mistakes, and free plans are
  slow. Zoro's checks limit the damage; they do not make a weak model clever.
- **Your model provider reads what Zoro reads for a task:** page text, file text, your request. Use a
  model on your own computer if that is not all right.
- **An answer can be wrong.** The receipt proves what Zoro did, not that its words are true.
- **Undo covers files, not the world.** A form that was sent stays sent.
- **Words Zoro searches for go to the search sites,** also after it read a private file. An invented web
  address asks first then; a search does not.
- A hostile page can still get out very little text, slowly, by the choice of which of its own links a
  model opens.
- A real ChatGPT sign-in survived a restart and renewal, and Zoro named a real usage limit. Signing out,
  an expired sign-in and going on with the next model were tested against stand-ins only. So was Telegram.
- Control of other apps was tested in private Hyprland and Sway sessions with small test apps, LibreOffice
  Writer and a file explorer in a terminal; not with many real apps.
- Chrome, Electron apps and Obsidian show Zoro no controls until you start them with a flag; `zoro doctor` names it.
- GNOME and KDE: the window, files, browser and voice should work, but were not tried there. Control of
  other apps does not work there.
- Wayland gives no app a global hotkey: you bind a key to `zoro-shell --toggle` yourself.
- Helpers (several agents for one task) and routing (a cheap model for simple tasks) are experimental and
  off. Direct routing saved time on one file listing. Two helpers took longer on paired arithmetic.

## Help, safety, development

[User guide](docs/USER_GUIDE.md) · [Report a security problem](SECURITY.md) ·
[Developer guide](docs/DEVELOPER.md) · [Write a plugin](docs/PLUGINS.md) ·
[Contribute](CONTRIBUTING.md) · [Changes](CHANGELOG.md) · [Licences](docs/LICENSES.md)

Zoro is free software under the [GPL, version 3 or later](LICENSE). It has no connection to any other
product, company or character with a similar name.
