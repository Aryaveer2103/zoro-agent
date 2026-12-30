<p align="center"><img src="docs/media/pointer.webp" width="220" alt="The Zoro pointer: a red mouse pointer with two eyes. It looks around and blinks."></p>
<h1 align="center">The open-source AI that runs your computer.</h1>
<p align="center">Say what you want. Zoro clicks, types and reads in your browser, your apps and your files,<br>with the AI plan you already pay for.</p>

<p align="center">
<a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.9/zoro-white-1080p.mp4">
<picture>
<source media="(prefers-color-scheme: dark)" srcset="docs/media/film-black.webp">
<img src="docs/media/film-white.webp" width="960" alt="The film: a red pointer wakes up, books a table on a website, turns a photo, makes an invitation, lives on a desktop as a small companion, and sits down in the Z of Zoro">
</picture>
</a>
<br><sub>The whole film, 68 seconds with sound: <a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.9/zoro-white-1080p.mp4">white</a> or <a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.9/zoro-black-1080p.mp4">black</a></sub>
</p>

```bash
curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
```

<p align="center"><b>One command, everything included.</b> Linux, alpha, 64-bit Intel or AMD. <a href="install.sh">Read the script</a> or see <a href="#install">what it installs</a>.</p>

## It lives on your desktop

A small Zoro sits on your screen, wherever you put it. Click it, say what should happen in the window in front of you, and get a coffee.
It works on in that one app for up to 30 minutes. Sending, deleting and paying wait for your yes.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/pet-black.webp"><img src="docs/media/pet-white.webp" width="960" alt="The small pointer is dragged across a desktop, clicked and told: Invite everyone on this list. It writes the invitation alone, waits before Send, and smiles when it is sent"></picture></p>

<sub>On Hyprland and Sway. It is off until you switch it on in Settings.</sub>

## Type it, or say it

Both start the same work. Press **Ctrl+Alt+V** and speak, say “Hello Zoro”, or type. Speech is recognised on your computer, without a graphics card.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/say-black.webp"><img src="docs/media/say-white.webp" width="960" alt="The same request, first typed into Zoro and then spoken"></picture></p>

## What you can ask for

<table>
<tr>
<td width="50%" valign="top">
<picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/birthday-black.webp"><img src="docs/media/birthday-white.webp" width="100%" alt="The finished invitation with photo, place and time"></picture>
<b>Plan a birthday</b><br>“Mia's birthday is on Saturday. Book a place and make the invitation.”
</td>
<td width="50%" valign="top">
<picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/compare-black.webp"><img src="docs/media/compare-white.webp" width="100%" alt="The pointer looks at three websites: full, closed, free"></picture>
<b>Compare web pages</b><br>“Which of these three places is free on Saturday?”
</td>
</tr>
<tr>
<td width="50%" valign="top">
<picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/form-black.webp"><img src="docs/media/form-white.webp" width="100%" alt="The pointer fills in a booking form, one card asks, the table is booked"></picture>
<b>Fill in a form</b><br>“Book a table for twelve at 3 pm.”
</td>
<td width="50%" valign="top">
<picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/slide-black.webp"><img src="docs/media/slide-white.webp" width="100%" alt="The pointer writes on a slide in LibreOffice Impress"></picture>
<b>Change a slide or a letter</b><br>“Write the title, the place and the time on this slide.”
</td>
</tr>
<tr>
<td width="50%" valign="top">
<picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/photo-black.webp"><img src="docs/media/photo-white.webp" width="100%" alt="The pointer becomes a lens, looks at a photo and turns it upright"></picture>
<b>Turn a photo</b><br>“This photo lies on its side. Turn it and save it.”
</td>
<td width="50%" valign="top">
<picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/behind-black.webp"><img src="docs/media/behind-white.webp" width="100%" alt="A person writes a letter in front while the pointer works in the window behind"></picture>
<b>Write behind your window</b><br>“Put the time on the invitation while I finish my letter.”
</td>
</tr>
</table>

<sub>The windows are recordings of Zoro at work, sped up or with the waiting left out. The websites, the mail app and the names are made up for the demo.</sub>

## Why Zoro

**Your plan, not ours.** Use the ChatGPT, Claude, Grok or Google plan you already pay for, an API key, or a model on your own computer.
Zoro has no account and costs nothing.

**It works behind you.** Zoro uses an app in the background while your window, pointer and keyboard stay yours. On Hyprland.

**It learns the job.** The first time, a model thinks. After that the steps can become a shortcut: 0.5 s instead of 6.1 s, without a model.

**You can take it back.** One click undoes every file change of a task.

## Make it yours

Ten colour schemes, your own two colours or those of your desktop. Moving backgrounds, your own picture or clip. A look can be saved as a file and
given to a friend.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/looks-black.webp"><img src="docs/media/looks-white.webp" width="820" alt="One window of Zoro in four looks; the pointer takes the colour of each"></picture></p>

## Why it is fast

| | | Measured |
| --- | --- | --- |
| **0.17 s** | for a click that is checked before and after | Median of 20 presses in a window with about 1,500 controls, until the effect was read back. 0.97 s before alpha.6 |
| **0.5 s** | for a job it has learned, instead of 6.1 s | Sorting twelve files, from Send to done, without the time for your OK |
| **0 tokens** | the second time | The learned job runs without a model. The first time took 7,400 tokens |

One laptop. [How it was measured, and every result](docs/BENCHMARKS.md), also the bad ones.

## Models

Any of these can do the thinking:

| Kind | Works with |
| --- | --- |
| Subscriptions | ChatGPT. Claude, Grok and Google through [your own Claude Code, Grok Build or Antigravity](docs/ENGINES.md); the last two are new and not yet tested with a real account |
| API keys | OpenAI, Anthropic, Google, xAI, Groq, OpenRouter |
| On your computer | Ollama, LM Studio |

With Claude Sonnet 5.6, 16 of 16 test tasks in apps, files and websites were right, and 6 of 8 that its builder had never seen.
Other models do less well.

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

## Control and privacy

- **It asks first.** One card shows the exact change. Unless you allow more for a task, nothing changes before you agree.
- **It has an undo.** One click takes back every file change of a task.
- It sees only the folder and the apps you allow. Password managers and the lock screen stay closed to it.
- It never types passwords, codes or card numbers, and refuses buttons that say they pay or order.
- Your model's provider receives what a task needs: text, and a picture of a window when Zoro has to look.
- A voice can start a task. It can never approve one.

## Limits

- The model decides how good the work is. An answer can be wrong, so check what matters.
- A form that was sent stays sent. Undo covers files.
- Working in apps needs Hyprland or Sway, not yet GNOME or KDE. There is no macOS version.
- Windows is experimental and has not been tried on a real PC.
- Some apps show Zoro little or nothing. The [full list](docs/USER_GUIDE.md#known-limits) names them.

## Contribute

Reports from GNOME, KDE and Windows help most right now. Start with [CONTRIBUTING.md](CONTRIBUTING.md).

[User guide](docs/USER_GUIDE.md) · [Compared with other projects](docs/COMPARISON.md) · [Write a plugin](docs/PLUGINS.md) ·
[Developer guide](docs/DEVELOPER.md) · [Changes](CHANGELOG.md) · [Security](SECURITY.md) · [Licences of parts](docs/LICENSES.md)

Zoro is free software under the [GPL, version 3 or later](LICENSE). It is not connected to any other product, company or
character with a similar name.
