<p align="center"><img src="installer/icon.svg" width="96" alt="The Zoro mark: a Z drawn in one line"></p>
<h1 align="center">Zoro</h1>
<h3 align="center">The open-source AI that runs your computer.</h3>
<p align="center">Say what you want. Zoro works in your files, browser and apps, with the model or subscription you already have.</p>
<p align="center">
<a href="https://github.com/Aryaveer2103/zoro-agent/releases"><img src="https://img.shields.io/github/v/release/Aryaveer2103/zoro-agent?include_prereleases&label=release&color=ffd400&labelColor=0b0c0e" alt="Latest release"></a>
<a href="https://github.com/Aryaveer2103/zoro-agent/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Aryaveer2103/zoro-agent/ci.yml?branch=main&label=tests&labelColor=0b0c0e" alt="Tests"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/licence-GPL--3.0-f3f4f6?labelColor=0b0c0e" alt="Licence: GPL 3.0 or later"></a>
</p>

![Zoro sorts a messy folder, sorts new files again without a model, and takes everything back](docs/media/demo.gif)

```bash
curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
```

**Linux, alpha.** 64-bit Intel or AMD. No root needed. [Read the script](install.sh) or see [what it installs](#install).

## What it does

**Files.** Sort, rename, search, write and summarise in a folder you choose. PDF, Word and Excel included. One click takes
all of it back.

**Browser.** Zoro reads pages, compares offers and fills in forms in a browser of its own. Watch it, or take over at any time.

**Apps.** Zoro uses the programs you allow, such as LibreOffice, GIMP or Obsidian. It works behind your window while you go on
typing in front.

## How it works

1. **Say it.** Type, hold a key and speak, or say "Hello Zoro".
2. **See it.** Zoro shows the exact change on one card. Unless you allow more for a task, nothing
   changes before you agree.
3. **Take it back.** Every task ends with a receipt. One click undoes all file changes.

## Why Zoro

**It works in the background.** Your window, your pointer and your keyboard stay yours while Zoro works in another app.
On Hyprland.

**It has an undo.** Zoro keeps the state before each file change and refuses to undo over your own later work.

**It learns.** After a task has worked, its steps can become a shortcut. The next time it runs without a model: no waiting for
answers, no tokens.

**It uses your model.** No Zoro account, no Zoro subscription, nothing to pay here.

## Models

| | |
| --- | --- |
| Subscriptions | ChatGPT, and Claude through [your own Claude Code](docs/ENGINES.md) |
| API keys | OpenAI, Anthropic, Google, xAI, Groq, OpenRouter |
| On your computer | Ollama, LM Studio |

## Privacy and control

- Speech is recognised on your computer. Listening uses no tokens, and Zoro answers with a voice.
- Zoro sees only the folder and the apps you allow. Password managers and the lock screen stay closed to it.
- It never types passwords, codes or card numbers, and it refuses buttons that say they pay or order.
- Your model's provider receives what a task needs: text, and pictures of a window when Zoro has to look.
- A voice can start a task. It can never approve one.

## Measured

| | |
| --- | --- |
| Real tasks in apps, files and websites | **16 of 16** right with Claude Sonnet 5.6; 9 of 16 in the version before |
| Tasks its builder had never seen | **6 of 8**, twice, and it said so when it was not done |
| Pressing a button in a very large window | **0.17 s**, checked; 0.97 s before |
| The same sorting job as a learned shortcut | **0.2 s and 0 tokens**; 4.2 s and 7,400 tokens with the model |

One laptop, one model. Other models do less well. All runs, with every missed goal and wrong answer:
[docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Limits

- The model decides how good the work is. An answer can be wrong, so check what matters.
- Undo covers files. A form that was sent stays sent.
- Apps work on Hyprland and Sway, not yet on GNOME or KDE. There is no macOS version.
- Windows is experimental and has not been tried on a real PC.
- Some apps show Zoro little or nothing. The [full list of limits](docs/USER_GUIDE.md#known-limits) names them.

## Install

The command above puts Zoro and its own browser into your home folder, about 1.5 GB. If your system lacks a package for the
window, it prints the command for Arch, Debian, Fedora or Ubuntu.

```bash
zoro demo         # a real sort and its undo, without an account or a model
zoro-shell        # the window, also in your applications menu
zoro doctor       # what works on your computer, and one fix per problem
zoro update
zoro uninstall    # keeps your data unless you add --delete-data
```

## More

[User guide](docs/USER_GUIDE.md) · [Compared with other projects](docs/COMPARISON.md) · [Write a plugin](docs/PLUGINS.md) ·
[Developer guide](docs/DEVELOPER.md) · [Changes](CHANGELOG.md) · [Security](SECURITY.md) · [Licences of parts](docs/LICENSES.md)

## Contribute

Reports from GNOME, KDE and Windows help most right now. Start with [CONTRIBUTING.md](CONTRIBUTING.md).

Zoro is free software under the [GPL, version 3 or later](LICENSE). It is not connected to any other product, company or
character with a similar name.
