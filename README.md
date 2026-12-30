<p align="center"><img src="docs/media/pointer.webp" width="220" alt="The Zoro pointer: a red mouse pointer with two eyes. It looks around and blinks."></p>
<h1 align="center">The open-source AI that runs your computer.</h1>
<p align="center">Say “Mia's birthday is on Saturday. Book a place and make the invitation.” Zoro does it in your browser and your apps.</p>

<p align="center">
<a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.7/zoro-white-1080p.mp4">
<picture>
<source media="(prefers-color-scheme: dark)" srcset="docs/media/film-black.webp">
<img src="docs/media/film-white.webp" width="960" alt="The film: a red pointer wakes up, books a table on a website, turns a photo, puts it on an invitation, does three jobs at once and sits down in the Z of Zoro">
</picture>
</a>
<br><sub>The whole film, 50 seconds with sound: <a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.7/zoro-white-1080p.mp4">white</a> or <a href="https://github.com/Aryaveer2103/zoro-agent/releases/download/v1.0.0-alpha.7/zoro-black-1080p.mp4">black</a></sub>
</p>

```bash
curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
```

<p align="center"><b>Linux, alpha.</b> 64-bit Intel or AMD. No root needed. <a href="install.sh">Read the script</a> or see <a href="#install">what it installs</a>.</p>

## What you can say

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

<sub>The windows are recordings of Zoro at work, faster than it was. The websites and names are made up for the demo.</sub>

## Why it is fast

| | | Measured |
| --- | --- | --- |
| **0.17 s** | for a click that is checked before and after | Median of 20 presses in a window with about 1,500 controls, until the effect was read back. 0.97 s two versions ago |
| **0.5 s** | for a job it has learned, instead of 6.1 s | Sorting twelve files, from Send to done, without the time for your OK |
| **0 tokens** | the second time | The learned job runs without a model. The first time took 7,400 tokens |

One laptop. [How it was measured, and every result](docs/BENCHMARKS.md), also the bad ones.

## Why Zoro

- **It listens on your computer.** Hold a key, or say “Hello Zoro”. Speech is recognised here, and listening uses no tokens.
- **It sees.** When a program does not say what is on it, Zoro looks at a picture of that one window.
- **It works behind you.** Your window, pointer and keyboard stay yours while it works in another app. On Hyprland.
- **It learns.** After a job has worked, its steps can become a shortcut that needs no model.
- **It uses your own model.** No Zoro account, no Zoro subscription, nothing to pay here.

## Models

| Kind | Works with |
| --- | --- |
| Subscriptions | ChatGPT. Claude, Grok and Google through [your own Claude Code, Grok Build or Antigravity](docs/ENGINES.md); the last two are new and not yet tested with a real account |
| API keys | OpenAI, Anthropic, Google, xAI, Groq, OpenRouter |
| On your computer | Ollama, LM Studio |

With Claude Sonnet 5.6, 16 of 16 test tasks in apps, files and websites were right, and 6 of 8 that its builder had never seen.
Other models do less well.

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
