# User guide

Say what you want, look at the card, agree. This page explains the rest.

## Start

1. [Install Zoro](../README.md#install) and open it from the applications menu or with `zoro-shell`.
2. Choose a model: your ChatGPT plan, your own Claude Code, a key, or a model on your computer. Keys go into
   your system keyring and never into a file. In a terminal: `zoro-models add groq`.
3. Choose a folder and type a task, for example: `Sort this folder: pictures into Pictures, PDFs into Papers`.
4. Zoro shows the exact change. Press **Go ahead**, and afterwards **Undo** if you do not like the result.

`/` shows the commands and Ctrl+K all actions.

## The first five minutes

```bash
zoro demo      # a real sort, its receipt and its undo, in a folder made for it; no account, no model
zoro doctor    # checks model, voice, browser, desktop and permissions; one exact fix per problem
```

The doctor changes nothing by itself. For a fix that needs no administrator it asks, and only a typed "yes" runs it.

## Continue with ChatGPT

Open Settings and choose **Continue with ChatGPT**. Finish in your browser and return to Zoro.
Use the model button beside the message box to choose a model listed for your plan. Zoro keeps
the sign-in in your system keyring. You can close and reopen the window without signing in again.

When the picker offers effort, choose **Fast** for short requests, **Balanced** for everyday work
(the default), or **Deep** for harder tasks. Set it before you pick the model. Zoro remembers the
model, but starts again with Balanced.

If you reach a usage limit, wait for the allowance to return or choose another available model.
Relay continues only with models you put on its list. **Manage usage** opens the provider's page.
**Sign out** disconnects Zoro. If sign-in expires, choose **Continue with ChatGPT** again.

## Use your own subscription: Claude, Grok or Google

| Your plan | Install its program | Then |
| --- | --- | --- |
| Claude | [Claude Code](https://code.claude.com/docs/en/setup) | Settings, Models, **Sign in**, choose a `claude-code:` model |
| SuperGrok, X Premium+ | [Grok Build](https://x.ai/cli). Omarchy: `omarchy pkg add grok-cli` | the same, a `grok-build:` model |
| Google | [Antigravity CLI](https://antigravity.google/docs/cli). Omarchy: `omarchy pkg add antigravity-cli` | the same, an `antigravity:` model |

For Grok and Google the terminal shows a link: open it in your browser, sign in there, and follow what the terminal says.
No terminal opens? Run `zoro-models sign-in grok-build` (or `antigravity`, `claude-code`). Grok Build and Antigravity are new
here and were tested without a real account. For Zoro they need one sign-in of their own, also if you use them in a terminal already.


If a program is installed, Settings shows it with the next thing to do. **Sign in** opens the program's own
sign-in in a terminal; Zoro does not see it. The models are
under "Your subscriptions".
It uses your plan and its limits. The company's terms apply to you; [ENGINES.md](ENGINES.md) links them.
Scheduled tasks and helpers need another model.

## Small things without a model

Write or say exactly that and nothing else: "open Downloads", "open example.com", "find invoice",
"set a timer for 10 minutes", "volume down", "a bit more", "next song", "what time is it", "undo that",
"what are you doing". Everything that is not exact goes to your model.

## Shortcuts

When the same kind of task has worked three times, Zoro offers to remember it. The card shows every step
and the sentence that starts it, for example "search {text_1} in the shop". After that the sentence runs
the steps without a model, and changes still ask. If a page looks different, Zoro says so and your model
goes on. Under **Memory → Skills** you can change the sentences, switch a shortcut off or delete it.
Zoro keeps no typed text. This works in the browser, for reading files, and for **sorting a folder by file type**:
Zoro keeps only the rule (pdf to Documents), looks into the folder again each time, and asks with the new plan.
Files of other types stay where they are. You need not wait for the third time: open **Memory → Skills** after a task.

**Notes about apps** are on the same page. Zoro adds one only after a task that worked; you can add your own.

## Let Zoro wait for something

Say or type `when the download is finished, tell me`. Zoro watches your download folder without a model.

Routines live under Autonomy, in "Scheduled tasks": every hour, every day, once, or when a new file appears.
They can only read; a change waits for you as a card. "Only when this page changes" compares a page without a
model and runs the routine only after a change. You also set the most tokens a day and which model they use.

To go on with the window closed, switch on "Also when my window is closed" there, or run
`zoro background on` (Linux with systemd). `zoro background status` says what it waits for and
`zoro background off` removes it.

## Several jobs at once

While a task runs, type the next one and press Enter. It runs beside the first, up to three in all. Each has its own
browser, its own token limit and its own receipt.

- Press **Give it a folder** first if the next job needs files. Two jobs never get the same folder, or one inside the other.
- A second job always asks before a change. The card says which job asks and how many questions come after it.
- **Stop** ends one job, **Stop all** and the stop key end them all. **Take back** undoes the changes of a finished job.
- The desktop, the clipboard, your own browser profile, programs and tool servers belong to the first task only.
- The model stays the same until all jobs are done. Routines wait too.

## Let Zoro work with files

Type `/files` (or use the button on the right) and choose **one folder**. The choice lasts until you quit
Zoro. `/folder` gives reading only. From a terminal: `zoro-shell --workspace-write-root ~/Downloads`.

Before a change you see every move and every edit. **Enter alone does nothing.** Click "Go ahead" or
press Ctrl+Enter. Esc says no.

Undo: the link under the answer, `/undo`, or `zoro rewind TASK_ID`. If you changed a file yourself since,
Zoro refuses to overwrite it and says so.

## Permission for one task

| | Files in your folder | Web forms | Isolated shell | Desktop apps |
| --- | --- | --- | --- | --- |
| **Asks first** (default) | asks | asks | asks | asks |
| **Files on its own** | does it, you can rewind | asks | asks | asks |
| **Files and isolated shell** | does it, you can rewind | asks before typing, selecting or clicking | does it | asks |

The choice goes back to "Asks first" when the task ends; the widest one also ends by itself after a while. In all three,
Zoro never types passwords, codes or card numbers, and refuses buttons whose words say that they pay or
order. It knows the usual words in English and a few other languages, so read a click before you approve it. If you chose a wider permission, a spoken command waits for you to press Enter.

**Rehearse** does the file work on a copy, then shows the exact difference and asks once. If the difference
is too long to show, it says so and lists the files. On the copy Zoro may also run programs, in its sandbox
and without a network; your folder is not in there. Anything that is not the copy still asks.

If you sign in to a site in Zoro's browser, press **Take over** first. From then on Zoro treats what its
pages show as private, and asks before an address could carry it away.

## Voice

The installer gets the voice files (about 870 MB); `zoro-voice-setup` does it again. Speech is recognised and spoken on your
computer, without a graphics card; nothing is sent anywhere.

- Click the microphone, or press Ctrl+Alt+V on Hyprland (see Keys), and speak.
- Turn on "Hello Zoro" in Settings to start without a key. The microphone is then always open on your
  computer, and nothing is kept.
- Talking, or the stop key, stops the speech.
- Take your time. A pause to think does not end the sentence, and the words appear while you speak.
- Spell short forms or say them: ATP, EDT, PDF. "Report dot pdf" becomes report.pdf. "Um" and repeated starts are left out.
- Typing, a cough or a door start nothing. When Zoro is not sure it heard you right, it shows the words and waits.

English is the default. `{"language": "auto"}` in `~/.local/share/Zoro/voice.json` listens in other languages too.

While you still speak, Zoro may already start its own empty browser. It opens no page and does nothing else before your
sentence has ended.

## Keys

| | On Hyprland | On other desktops |
| --- | --- | --- |
| Talk; press again when you have finished | Ctrl+Alt+V | bind `zoro-shell --voice` |
| Show or hide the window | Ctrl+Alt+Z | bind `zoro-shell --toggle` |
| The small bar | Ctrl+Alt+Space | bind `zoro-shell --quick` |
| Stop everything | Ctrl+Alt+Backspace | bind `zoro-shell --stop` |

In Zoro's own window, Ctrl+Space always talks. On Hyprland Zoro sets its keys itself while it runs and changes none of your files. A key
that already does something is never taken: Zoro then tries Super+Alt and Ctrl+Alt+Shift. Settings, Keys shows what it got.
`zoro-shell --no-keys` turns this off. To bind them yourself, for example in an old `hyprland.conf`:

```
bind = CTRL ALT, Z, exec, ~/.local/bin/zoro-shell --toggle
bind = CTRL ALT, SPACE, exec, ~/.local/bin/zoro-shell --quick
bind = CTRL ALT, V, exec, ~/.local/bin/zoro-shell --voice
bind = CTRL ALT, BackSpace, exec, ~/.local/bin/zoro-shell --stop
```

No key can approve anything.

## Apps on your desktop

Settings, "Apps Zoro may use": write down each app and what Zoro may do there. It works on Hyprland and
Sway and starts at the next start of Zoro. Install `grim` if Zoro should also look at pictures of an
allowed window.

- **Mouse, menus, drag and drop:** each with a question. For a form Zoro shows all steps on one card, checks them all first
  and stops at the first surprise.
- **In the background (Hyprland):** "Open ... in the background and ...". The app opens on a workspace of its own named
  `zoro`. Your window, pointer and workspace stay as they are. What needs the real mouse cannot be done there; Zoro says so.
- **"Show me how to ..."** marks the right control on your screen. The click stays with you.
- **Apps that show no controls,** such as a drawing: Zoro may click a point in a picture. Before the first picture it says
  who receives it, and the card shows the exact point. This works only in the window, not in the terminal.
- **Chrome, Electron apps and Obsidian** hide their controls until you start them with `--force-renderer-accessibility`.
  `zoro doctor` names the open ones and the exact command.

Zoro stops when the screen is locked or a password window is open, never works in a password manager, and waits while you
use the mouse or type in that window.

## Zoro on your desktop

Settings, "On your desktop" (Hyprland and Sway). A small Zoro then sits above your windows. Drag it where you like.

1. Look at the window you want help with and click Zoro, or press the talk key while Zoro's window is hidden.
2. Say or type what should happen. The bubble names the window it is about.
3. **Start, ask me** asks before every change. **Do it while I'm away** goes on alone in that one app, for up to 30 minutes.

While you are away, sending, deleting, paying, signing in, closing and printing still wait for you, and so does a button Zoro cannot read. Browsers, terminals, mail, chat and file
managers always ask. Zoro judges a button by its name, so a harmless word on a button that does something final can fool it: save your work before you go. Your model's
provider sees the content of that window.

A click on Zoro while it works folds the bubble away. **Stop** ends the task. "Hide me" switches it off.

## How it looks

Settings, "Look": colours, light or dark, background, text size and font. "My own" makes a scheme from two colours. The background can be a moving one, your wallpaper, or a picture or clip of
yours, with its own dimming and blur. "Share this look" saves it as a file that a friend can open in the same place.

## Switches

```bash
zoro powers                     # what is on
zoro powers on clipboard        # what you copied, asks each time
zoro powers on own_browser      # a browser profile that you sign in to yourself
zoro browser sign-in            # open that profile and sign in; "forget" deletes it
zoro limits --tokens 200000     # hard limit for one task
zoro limits --relay groq:openai/gpt-oss-120b ollama:qwen3:4b
zoro drill                      # attack your own setup with harmless fakes
```

## Tool servers and plugins

```bash
zoro mcp add NAME npm:PACKAGE   # or pypi:PACKAGE; see zoro mcp add --help
zoro plugin check FOLDER        # what it is; installs nothing
zoro plugin add FOLDER
```

They run in a sandbox without your files, keys or local network, unless you give one folder or name the
hosts. They need `bubblewrap` and a systemd user session. See [PLUGINS.md](PLUGINS.md).

**Ubuntu 24.04 and newer** block what the sandbox needs. Ubuntu has its own rule that allows it for
Bubblewrap only:

```bash
sudo apt install bubblewrap apparmor-profiles
sudo install -m 644 /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

## Let another agent use Zoro's file tools

```bash
zoro serve ~/Documents/Taxes               # in your own terminal; add --read-only for no changes
claude mcp add zoro -- zoro serve --connect    # once, for Claude Code; other agents start the same command
```

It is off until you start it and ends with Ctrl+C. One program at a time gets this one folder. First you let it in, then
every change asks you, in that terminal and nowhere else. When it leaves you see the receipt and the command that takes it all
back. An agent that may also run any command on your computer can change files without Zoro. Switch its own file
and terminal tools off if everything should go through Zoro.

## Telegram

Create a bot with [@BotFather](https://t.me/BotFather), then run `zoro telegram setup`. It asks for the
token without showing it and pairs with **your** chat only. From your phone you can start a task, ask for
the status and stop. A question is answered at the computer. Telegram can read these messages.

## Where things are

| | |
| --- | --- |
| Your settings, memory, undo history | `~/.local/share/Zoro` |
| A record of each task (what it read and did) | `~/.local/share/Zoro/runs`, delete what you like |
| Voice models | `~/.local/share/Zoro/models` |
| The program | `~/.local/share/zoro-agent` |
| Keys | your keyring; `zoro-models remove PROVIDER` or `zoro-models purge` |

Zoro sends nothing to its makers. Your requests go to the model provider you chose, and web tasks go to
the sites they need.

## When something goes wrong

| You see | Do this |
| --- | --- |
| "HTTP 429 ... it asks for a pause of ..." | Your provider's limit. Wait, choose another model, or set a relay. |
| "The window needs GTK 3 and WebKitGTK 4.1" | Run `~/.local/share/zoro-agent/install.sh --update`; it installs what your system lacks. |
| "The browser is not installed" | `zoro update` |
| The key cannot be stored | A Secret Service must run: GNOME Keyring or KWallet. |
| The window is gone | The close button only hides it. Open Zoro from the menu again. **Quit Zoro** in the command list (Ctrl+K) ends it. |
| No sound or microphone | Install PortAudio (`portaudio`, `libportaudio2`) and check your sound settings. |

## Windows (experimental)

The code has a Windows installer, `installer/install.ps1`, and automatic tests run on Windows. Nobody has
used this version on a real Windows PC. Expect problems, and please report them.

## Teach me

Open a site's home page in Zoro's temporary Chromium window. When the task ends, go to
**Memory → Teach me**. Try a search field labelled Search, then a Filter button on that same
page. Click **Finish teaching**. Read the steps, rename the skill or remove trailing steps.
**Review and save** opens a separate approval card. Discard drops the draft.

The demonstration accepts a small set of named controls on one page. It stores a blank parameter
for text. You supply it at replay. Forms, frames, account profiles, navigation, passwords and
shopping are outside this first version. Each replay finds the controls again and applies the
usual permissions. A changed or ambiguous target can stop replay.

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
- Control of other apps was tested in private Hyprland and Sway sessions with small test apps, LibreOffice, GIMP, Obsidian,
  Files and Chromium; not with many real apps.
- In the background Zoro cannot open an app's menu, because an open menu would take your keyboard. It says so.
- Chrome, Electron apps and Obsidian show Zoro no controls until you start them with a flag; `zoro doctor` names it.
- GNOME and KDE: the window, files, browser and voice should work, but were not tried there. Control of
  other apps does not work there.
- Zoro refuses to open its data folder through a link, for example a `models` folder that points to another disk. It says so.
- Zoro sets its keys itself only on Hyprland. On other Wayland desktops you bind them yourself.
- Helpers (several agents for one task) and routing (a cheap model for simple tasks) are experimental and
  off. Direct routing saved time on one file listing. Two helpers took longer on paired arithmetic.
