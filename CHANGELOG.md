# Changes

The format follows [Keep a Changelog](https://keepachangelog.com), and versions follow
[Semantic Versioning](https://semver.org).

## 1.0.0-alpha.9 (2026-12-31)

- A new window: calmer, softer, with readable text, and Zoro itself as the living pointer. New logo.
- Your own look: ten colour schemes, your own two colours or those of your desktop, five moving backgrounds, your own picture or clip. A look can be shared as a file.
- Much better listening: Parakeet Ultra runs on every computer without a graphics card. It writes ATP, EDT or report.pdf as you mean them, waits while you think, shows the words while you speak, and
  ignores typing, coughs and doors. Older installations: run `zoro-voice-setup` once.
- Zoro on your desktop (Hyprland and Sway): click it, say what should happen in the window in front of you, and go. "Do it while I'm away" works in that one app for up to 30 minutes; sending, deleting and paying
  wait for you. It is off until you switch it on, can be moved and has the talk key.
- One command installs everything: also missing system packages (your system asks for your password) and the voice files. Then the window opens.
- Opening Zoro while it already runs shows its window. Before, nothing seemed to happen, because closing the window only hides it.
- After an update the new version takes over from an old one that still runs. A running task is never stopped without a question.
- A start from the menu that fails now says so in a notification.
- Without a working speaker, voice stayed on "still loading" for ever. Zoro now listens and answers in writing.
- On Hyprland Zoro sets its own keys while it runs: Ctrl+Alt+V to talk, Ctrl+Alt+Z for the window. It takes only free keys and changes no file.
- A question reads like a text: long lines in one piece, and quotation marks and codes only where a hidden or look-alike character would otherwise go unnoticed.
- A program that connects again while Zoro still writes its receipt waits a moment. It was turned away.
- Antigravity on a busy computer: a step could be refused as chosen too early, or a job could end without an answer, because the program told its count before its text.

## 1.0.0-alpha.8 (2026-12-30)

- Use a Grok or Google plan through your own Grok Build or Antigravity program, like Claude Code. New, and tested without a real account.
- `zoro-models sign-in` opens a program's own sign-in in a terminal.
- ChatGPT, Gemini and Grok models chosen in the window can see pictures of a window again. They were taken for models without sight.

## 1.0.0-alpha.7 (2026-12-30)

- A file that another program changed after Zoro read it is read again before Zoro answers or acts.
- A menu that closed because you clicked on the card is opened again, and the entry is compared with the card.
- After you answered a card in Zoro's window, the app gets the keyboard back for the step you allowed.
- Zoro's browser opens without taking the keyboard away from the window you are typing in (Hyprland and Sway).
- Text with several lines in LibreOffice is no longer taken for a failure because it became paragraphs.

## 1.0.0-alpha.6 (2026-12-30)

- Real apps: more tasks in LibreOffice, GIMP, Obsidian and Files are finished, with fewer steps.
- Acting in an app is about five times faster in large windows. Zoro reads again only what the app reports as changed.
- Steps in an app can become a learned shortcut, and then run without a model. Changes still ask.
- Pictures: a small overview first, then only the part that matters, sharp. Zoro finds, zooms and finds again before it clicks.
- When the connection is lost, Zoro waits and goes on. After a crash it offers to continue, and starts nothing by itself.
- When something else changes during a task, Zoro stops and offers to take its own work back.
- Routines say how much disk, which sources and how many tokens they use, and report runs that were missed.
- In a window behind yours Zoro opens no menus and sends no menu keys, because they would take your keyboard.
- An action without a visible effect is not repeated.
- Keys that would press a payment button are refused, like the button itself.
- A folder is listed whole, up to 100 entries at a time instead of 10.
- `zoro demo` keeps its undo apart from yours, and a partial undo is shown as a failure.
- The Team screen is gone: several readers were slower than one agent when measured.
- An app and a folder can be used in the same task.
- Claude Code renewing its own sign-in is no longer taken for a change by the agent.

## 1.0.0-alpha.5 (2026-12-30)

- Apps on your desktop: scroll, right-click, double-click, drag, sliders and open menus, each with a question.
- Several desktop steps on one card. All are checked before the first, and Zoro stops at the first surprise.
- Work in the background on Hyprland: your window, pointer and workspace stay as they are.
- Clicks in a picture, only where an app shows no controls. The card shows the exact point. Before the first picture Zoro
  says who receives it.
- "Show me how to ..." marks the right control and leaves the click to you.
- Zoro does not touch the desktop when the screen is locked, a password window is open or the app is a password manager,
  and waits while you use the mouse or type in that window.
- `zoro demo`: a real sort, receipt and undo without an account or a model. `zoro doctor`: one exact fix per problem.
- `zoro serve`: another agent may use Zoro's file tools for one folder. Only you can answer, in Zoro's terminal.
- Voice: Zoro's browser starts while you still speak.
- Cards for the desktop say which one it is ("Delete" beside "Spam 1") and what a switch changes from and to.
- An agent or MCP server that is stopped while it starts leaves no empty sandbox process behind.
- Lists in GTK 3 apps are no longer taken for hidden after scrolling, and a number field really takes its value.

## 1.0.0-alpha.4 (2026-12-29)

- A small background service, off by default: timers, downloads and routines go on with the window closed.
- "When the download is finished, tell me" works without a model.
- Routines have a daily token limit, a model of their own, and can wait until a page changes.
- Up to three jobs at once, each with its own browser, folder, limit and receipt. One place for their questions, and
  every card names its job. Stop one or all.
- Sorting a folder by file type can become a shortcut: the same sentence sorts new files without a model, after the same
  question, and one click takes it back.
- Claude Code is no longer switched off when it renews its own sign-in during a task, or when you use it yourself
  beside Zoro.
- When the write check cannot run, the card says what it needs.
- Routines that wait for a page to change work now with real pages, and a lost connection is no change.
- A right answer is no longer refused for saying that another page failed with "HTTP 500".
- Long pages: Zoro finds words anywhere on them and goes to the section that a link names. Lists of products or news
  are read whole. Before, it could say that words were not on a page when it had not read all of it.
- Faster: after a click Zoro waits until the page has really changed, so the model needs fewer looks. The first
  reading step of a plan starts while the model still writes. Large app windows are read and typed into faster.
- Before "done" Zoro looks once for something against it: a page that still loads, a field marked as wrong, an
  empty required field. It reads back what it typed.

## 1.0.0-alpha.3 (2026-12-29)

- Use the Claude Code that you installed and signed in to. It thinks; Zoro gives it the tools, asks, records
  and undoes. It runs in a sandbox and its own tools are off. See docs/ENGINES.md.
- The model menu has three groups: your subscriptions, API keys, and models on this computer.
- Exact small commands run without a model: open, find, list, undo, timers, volume, media keys, windows,
  clock, battery, status, and "again", "a bit more", "undo that".
- An answer from general knowledge says so and has a "Check it" button.
- Far fewer tokens: only the tools that a task needs, only what changed on a page, and the answer together
  with the last file change.
- Shortcuts: after three successes of one kind Zoro offers to keep the steps. Your own sentence starts them
  without a model. Each step is checked, and at the first difference your model goes on.
- Short notes about apps and sites, only from tasks that worked. You can read, change and delete them.
- A new tool finds files by name or text in the folder you chose (Linux).
- If that program crashes, Zoro starts it again once, says so, and goes on from its own record.
- docs/BENCHMARKS.md: scripts to measure all this yourself.

## 1.0.0-alpha.2 (2026-12-29)

- ChatGPT effort settings, model discovery, clearer refusals and interruptible streaming.
- Browser tasks ask before clicks, typing and selections. Permission cards show ordinary words.
- Skills can learn a few common search and filter steps from a demonstration on one page.
- Voice starts long replies earlier. See the measured times and missed targets in docs/RESULTS.md.
- Tighter plugin, tool server and folder checks. Reauthorise folder access for older grants.
- A card for typing or choosing on a web page shows the exact text or choice, not only its length.
- Zoro names a ChatGPT usage limit that arrives after the answer has begun, and the relay can take over.
- Zoro keeps your ChatGPT model when it starts without a connection.
- A right answer that names the ID of its receipt is no longer refused as an invented number.
- Hyprland: a click reaches the app when no mouse is attached. It was lost, and reported as done.
- Desktop control is now tested in Hyprland too. Windows stays experimental.

## 1.0.0-alpha.1 (2026-12-28)

The first public version.

- A window with one conversation, the steps beside it, and a small quick bar.
- Work in files, a browser, documents, and allowed apps on Hyprland and Sway.
- Permission for one task, rehearsal on a copy, rewind, receipts, a token limit and a relay.
- Local voice with "Hello Zoro"; speech never approves.
- Memory that asks before it keeps something.
- Tool servers (MCP) and plugins in sandboxes; Telegram as a remote.
- `zoro drill`: harmless attacks on your own setup.
- Models: ChatGPT sign-in, OpenAI, Anthropic, Google, xAI, Groq, OpenRouter, Ollama, LM Studio and others
  with the same interface.
- One-command install, update and uninstall on Linux. Windows is experimental.
