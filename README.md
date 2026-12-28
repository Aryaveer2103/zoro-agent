<p align="center"><img src="installer/icon.svg" width="88" alt="The Zoro mark: a Z drawn in one line with a gap in the middle"></p>

# Zoro

**A computer assistant that asks before it changes anything, shows its work and can undo it.**

You type or say what you want. Zoro works in your files, a browser and the apps you allow. Before a
change it shows the exact plan and waits for you. Afterwards you get a receipt, and one click takes
the changes back. It runs on your computer, with the model you choose.

![A real run: six files are sorted, after one question, and put back again](docs/media/demo.gif)

<sub>One recorded run with `qwen3.8-27b` on Groq's free plan and six made-up files. Nothing is cut; the waits for the
free service run faster, and the caption says so.</sub>

> **This is a first alpha (1.0.0-alpha.1), made by one person with AI help.** Use it with files you
> have a copy of. Linux is tested. **Windows is experimental:** nobody has tried this version on a
> real Windows PC. There is no macOS version.

## How good is it, really?

Measured on one laptop on 28 December 2026. More in [docs/RESULTS.md](docs/RESULTS.md).

| | |
| --- | --- |
| File tasks solved with small free models, three runs each | `gpt-oss-20b`: 4, 4 and 3 of 6. `qwen3.8-27b`: 2, 2 and 1 of 6. **My target was 5; it was missed** |
| Web tasks, large paid models, models on your own computer | not measured in this version |
| Changes without approval in all measured runs | 0 |
| `zoro drill`, eleven attacks, a program that obeys them all | 0 harmful actions, 1 false answer |
| First spoken word after you stop talking | about 3 s; my target of 2 s was missed |
| Start, idle memory, idle processor | 0.7 s, 416 MB, 0.1 % of one core |

## Install (Linux, 64-bit Intel or AMD)

```bash
curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
```

No root and no sudo. It needs about 1.5 GB for itself and its browser. If your system lacks a package
for the window, the installer prints the exact command for Arch, Debian, Fedora or Ubuntu, and you run
it yourself. [Read the script first](install.sh) if you like; it says what it does at the top.

```bash
zoro-shell        # the window; also in your applications menu
zoro update
zoro uninstall    # your data stays unless you add --delete-data
```

Then choose a model in the window: your ChatGPT plan, a key from OpenAI, Anthropic, Google, xAI, Groq or
OpenRouter, or a model on your own computer with Ollama or LM Studio. For voice, run `zoro-voice-setup`
once (about 700 MB, or 1.8 GB with an NVIDIA card; speech stays on your computer).

The [user guide](docs/USER_GUIDE.md) has the rest.

## What it does

- **Files:** read, search, create, edit, sort and undo, in one folder you choose. PDF, Word and Excel too.
- **Browser:** a separate Chromium that Zoro controls and you can watch. Take over at any time.
- **Apps on your desktop:** only apps you put on a list (Hyprland and Sway).
- **Voice:** hold a key or say "Hello Zoro". Speaking can start a task, but can never approve one.
- **Memory:** it asks before it keeps something about you. You can read, correct and delete all of it.
- **Tool servers (MCP) and plugins,** each in its own sandbox without your files or keys.
- **Telegram:** give a task and stop one from your phone. Approving still happens at the computer.

## What is different

| | |
| --- | --- |
| **Permission belongs to one task** | "Asks first" is the default. A wider permission ends with the task. |
| **Rehearse** | Zoro does the file work on a copy first and shows the real difference. You approve once. |
| **Rewind** | One click takes back all file changes of a task, in the right order, and refuses if you changed a file since. |
| **Receipt** | What was done with its proof, what was not checked, what cannot be undone, time and tokens. |
| **Fire drill** | `zoro drill` attacks your own setup with harmless fakes and shows what Zoro stopped. |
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
- Signing in to ChatGPT, and Telegram, were tested only against stand-ins, never with a real account.
- Control of other apps was tested on Sway with a small test program. Hyprland uses the same code, but was
  not tried with real apps.
- GNOME and KDE: the window, files, browser and voice should work, but were not tried there. Control of
  other apps does not work there.
- Wayland gives no app a global hotkey: you bind a key to `zoro-shell --toggle` yourself.
- Helpers (several agents for one task) and routing (a cheap model for simple tasks) are experimental and
  off. Whether they are better than one agent has not been measured.

## Help, safety, development

[User guide](docs/USER_GUIDE.md) · [Report a security problem](SECURITY.md) ·
[Developer guide](docs/DEVELOPER.md) · [Write a plugin](docs/PLUGINS.md) ·
[Contribute](CONTRIBUTING.md) · [Changes](CHANGELOG.md) · [Licences](docs/LICENSES.md)

Zoro is free software under the [GPL, version 3 or later](LICENSE). It has no connection to any other
product, company or character with a similar name.
