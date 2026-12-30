<h1 align="center">
<picture>
<source media="(prefers-color-scheme: dark)" srcset="docs/media/zoro-dark.svg">
<img src="docs/media/zoro-light.svg" height="84" alt="Zoro">
</picture>
</h1>
<h3 align="center">The open-source AI that runs your computer.</h3>
<p align="center">Say what you want. Zoro works in your files, browser and apps, with the model or subscription you already have.</p>
<p align="center">
<a href="https://github.com/Aryaveer2103/zoro-agent/releases"><img src="https://img.shields.io/github/v/release/Aryaveer2103/zoro-agent?include_prereleases&label=release&color=ffd400&labelColor=0b0c0e" alt="Latest release"></a>
<a href="https://github.com/Aryaveer2103/zoro-agent/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Aryaveer2103/zoro-agent/ci.yml?branch=main&label=tests&labelColor=0b0c0e" alt="Tests"></a>
</p>

<p align="center">
<a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.6/zoro-film-1080p60.mp4"><img src="docs/media/film.webp" width="960" alt="Zoro shows its plan, files fly into three folders, one press on Undo brings them all back. Click for the whole film with sound."></a>
<br><sub><a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.6/zoro-film-1080p60.mp4">Watch the film</a>, 48 seconds with sound (MP4, 60 MB)</sub>
</p>

```bash
curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
```

**Linux, alpha.** 64-bit Intel or AMD. One command, everything included. [Read the script](install.sh) or see [what it installs](#install).

## What it does

### Files

Sort, rename, search, write and summarise in a folder you choose. PDF, Word and Excel included. One click takes all of it back.

<img src="docs/media/files.webp" width="100%" alt="A recording at its real speed: Zoro asks, the person agrees, twelve files are sorted into three folders and then taken back">

### Browser

Zoro reads pages, compares offers and fills in forms in a browser of its own. Watch it, or take over at any time.

<img src="docs/media/browser.webp" width="100%" alt="Zoro's browser on a practice page: it types a name, chooses the 10:40 boat, enters two seats and holds them">

### Apps

Zoro uses the programs you allow, such as LibreOffice, GIMP or Obsidian, also behind your window while you go on typing.

<img src="docs/media/apps.webp" width="100%" alt="A picture in GIMP before and after the task: turn harbour.png upright and save it">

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

| Kind | Works with |
| --- | --- |
| Subscriptions | ChatGPT. Claude, Grok and Google through [your own Claude Code, Grok Build or Antigravity](docs/ENGINES.md); the last two are new and not yet tested with a real account |
| API keys | OpenAI, Anthropic, Google, xAI, Groq, OpenRouter |
| On your computer | Ollama, LM Studio |

## Privacy and control

- Speech is recognised on your computer, without a graphics card. Listening uses no tokens, and Zoro answers with a voice.
- Zoro sees only the folder and the apps you allow. Password managers and the lock screen stay closed to it.
- It never types passwords, codes or card numbers, and it refuses buttons that say they pay or order.
- Your model's provider receives what a task needs: text, and pictures of a window when Zoro has to look.
- A voice can start a task. It can never approve one.

## Measured

| Test | Result |
| --- | --- |
| Real tasks in apps, files and websites | **16 of 16** right with Claude Sonnet 5.6; 9 of 16 in the version before |
| Tasks its builder had never seen | **6 of 8**, twice, and it said so when it was not done |
| Pressing a button in a very large window | **0.17 s**, checked; 0.97 s before |
| The same sorting job as a learned shortcut | **0.5 s and 0 tokens**; 6.1 s and 7,400 tokens with the model |

One laptop, one model. Other models do less well. All runs, with every missed goal and wrong answer:
[docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Limits

- The model decides how good the work is. An answer can be wrong, so check what matters.
- Undo covers files. A form that was sent stays sent.
- Apps work on Hyprland and Sway, not yet on GNOME or KDE. There is no macOS version.
- Windows is experimental and has not been tried on a real PC.
- Some apps show Zoro little or nothing. The [full list of limits](docs/USER_GUIDE.md#known-limits) names them.

## Install

One command gets everything: Zoro, its own browser, the voice files and the packages your system lacks (Arch, Debian, Fedora, Ubuntu).
It shows that last command first, and your system asks for your password. The rest needs no root and stays in your home folder, about
2.3 GB. Then the window opens and you choose a model.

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
