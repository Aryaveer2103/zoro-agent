# Architectural decisions

## 2026-12-30: D231 Zoro on the desktop, and "do it while I'm away"

The owner wants to point at what is on the screen, say what should happen to it, and leave. The companion is a small process of its own (GTK 4, layer
shell): one process cannot have GTK 3 for the window and GTK 4 as well. It gets no key and no token, reads one JSON line per change, answers with one
line per click, and can approve nothing: a question opens the window.

A click names the window in front. That click, and only it, hands the window over: `Hand` holds its id, process and title, and the desktop tools may use this one app until the
task ends. "Start, ask me" asks as always. "Do it while I'm away" is a new permission for one task: ordinary steps in this one app need no
question for at most 30 minutes (its dialogs are windows of their own). Every step says itself whether it touches that app and whether it is final. Sending, deleting,
paying, signing in, closing, printing, agreeing, an unnamed button and a name in a script Zoro does not know all still ask.
Browsers, terminals, mail, chat, file managers and programs that run other programs never get this mode, because one ordinary step there can reach
anything. The rule reads names, so it can miss a button whose harmless word does something final; undo covers files only. The guide says so.

Heard words start by themselves after three seconds only when the recognition was sure, only in the asking mode, and typing stops the countdown.
On Sway the companion keeps the keyboard while its bubble is open, since Sway gives it back to the app below at each change of size and the words
went into the person's document.

Several steps can come as one list. While the person is away, the steps before the first final one are planned and done; the list stops there, and the
model is told to ask for that step alone. Before, one "Send" at the end made the whole list wait. The card then shows only the step that really needs the person.

A place during a drag can be measured in the small window or in the one that has just grown, and on a busy computer nobody says which. `tracked` decides
from what is possible on this screen and from the last place. The jump into the corner was seen in recordings on a busy computer and not since; the desktop test with a
paused companion passes with the old code too, so the calculation tests are what guards it.

Tests: the real shell, companion, mouse and app with a made-up model, on Sway and Hyprland (`tests/test_pet_linux.py`).

## 2026-12-30: D230 A window that invites, and looks as each person likes

The owner found the window boxy, the small grey text amateurish, and had no wish to work in it. The start screen is now one friendly question and one large
message box; everything else appears when it is needed. Text is Hanken Grotesk with Newsreader for the greeting, chosen from pictures of the real window at 150 percent; small text
is larger and darker. The character of the film is the mark: it shows the state, blinks, and does nothing else at rest.

Ten colour schemes, an own one from two colours, or the colours of the desktop. All are computed in OKLCH from a hue, so each text pair reaches 4.5:1 by
construction; `tests/test_contrast.py` checks them. Five moving backgrounds, or an own picture or clip with its own dimming and blur. A look can be saved as a file and
given away; it holds checked values, never code. A moving background costs 5 to 8 percent of one core on the laptop of the owner, and nothing when the window is not in front.

## 2026-12-30: D229 Parakeet Ultra listens, and a pause is not the end

Seven recognisers were measured on the laptop with the same 77 difficult clips (short forms, pauses inside a sentence, filler words, a television behind the
voice, 23 noises) and with real recordings. Word errors in percent, after Zoro's own tidying:

| | Commands | Short forms | Pauses | Fillers | Television | Real speech | Noise taken for words | ms per command |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Parakeet Ultra, 8 bit, processor** | 1.9 | 4.2 | 2.1 | 6.7 | 0 | 8.8 | 1 of 23 | 503 |
| Fluid Speech Pro | 1.7 | 4.2 | 1.0 | 1.7 | 2.9 | 8.3 | 1 of 23 | 912 |
| Fluid Speech Pro, clean | 1.3 | 2.1 | 1.0 | 3.3 | 0 | 9.9 | 1 of 23 | 849 |
| Cohere Transcribe 2.0 nano | 0.9 | 0 | 1.5 | 1.7 | 23.5 | 8.1 | 1 of 23 | 492 |
| Qwen3-ASR 0.6B | 1.3 | 5.2 | 6.6 | 13.3 | 23.5 | 9.8 | 5 of 23 | 1123 |
| Whisper small.en, processor (before) | 2.1 | 3.1 | 5.7 | 10 | 11.8 | 13.4 | 4 of 23 | 585 |
| Whisper large-v3-turbo, NVIDIA card (before) | 0.6 | 5.2 | 1.0 | 15 | 0 | 11.2 | 1 of 23 | 434 |

Parakeet Ultra is not first in every column. It is among the fastest, needs no graphics card, is not disturbed by a television, knows 25 European languages and has a free licence
(CC BY 4.0). The nano model needs an unreleased version of its runtime and followed the television. Whisper stays for a person who chose it, and for other languages.

While a person speaks, the words appear. A finished sentence waits 2.3 s, one that ends with "and" or "for the" 3.5 s, so a pause to think is no end. `voice/tidy.py` then removes "um",
repeated starts and noise, and writes A T P as ATP and "report dot pdf" as report.pdf. It changes only what is certain. A sound without speech starts nothing. Below a certainty the text waits for the
person: this catches 8 of 14 wrong sentences and stops 4 of 102 right ones. Through the real loop 49 of 54 commands came out exactly right, and two more after the last rule; three
kept one wrong word. Two coughs were still written down and are now dropped. Smart Turn, a model that hears whether a turn is over, was tried and left out: it caught 5 of 22 early ends.

## 2026-12-30: D228 Opening Zoro always leads to a window

After an update the owner opened Zoro from the menu and nothing happened. The close button only hides the window, so the old version was
still running. The new one found it, printed "already running" for a terminal that nobody saw, and ended.
A second start now asks the running shell which version it is, with three more fixed words on the control socket. The same version shows its
window. A different one quits when it is idle and the new one opens; with a task it shows its window and keeps working. A version from before these words, or
one that does not answer, is closed only after a yes in a system dialog. Any start that fails without a terminal says so in a notification.
The tests also found that a shell which was still starting could lose its socket to a second one; a lock file now orders starts and quits. On
Windows a second start signals the running shell to show its window; a version change is not handled there.

## 2026-12-30: D227 One command installs everything

The owner wants a setup without steps. The installer now also gets missing system packages and the voice files, and opens the window at the
end. It looks for the libraries themselves, not for package names, and does nothing when all are there. If some are missing it
prints the exact command and runs only that one with `sudo`, on the person's own terminal; without a terminal, without `sudo` or on an unknown system it
prints it as before. Everything else still runs without more rights. A refused password or a broken voice download does not end the installation.
`--no-system`, `--no-voice` and `--no-start` turn the new parts off. This replaces "Zoro never installs them itself".

## 2026-12-30: D226 Zoro sets its own keys on Hyprland

People had to write four binds into a file before they could speak from anywhere, and nobody knew the key. Hyprland takes new keys while it
runs, so the shell adds them at its start and removes them at its end. No file of the person is read or changed. A key that already does
something is never taken. A reload of the settings forgets the keys, so Zoro listens for it and sets them again. Each key runs one of the four fixed words
of the control socket, which can approve nothing. The key starts one small file instead of the whole program: 0.04 s instead of 0.7 s.

## 2026-12-30: D225 Grok Build and Antigravity as engines, over ACP

People asked to use the plan they already pay for. Copying a login out of another program is out of the question, so
Zoro starts the vendor's unmodified program, as with Claude Code (D173), here over the Agent Client Protocol. The rules are the same:
Zoro's tools only, Zoro's cards, a box with a gate to the vendor's hosts. The program asks its client before each tool; Zoro answers
"once" for Zoro's own tools, because the person decides on the card behind it, and stops the task when it asks for or uses any other.

Their settings folders hold hooks, plugins and rules that a program could change for the next task, and other sessions use them. So
each gets a folder that only Zoro uses, with one sign-in of its own. Only the sign-in file stays in it. A link or a second name in
its place is thrown away. A lock keeps two tasks from cleaning each other's folder.

Differences found by running the real programs against a made-up model: Grok Build turns pictures into text, so it is not offered
sight. Antigravity waits for minutes at a limit without a word, so three quiet minutes on the program's side end the task with that reason;
waiting for the person or for a tool does not count. Both read the list of tools once, so they get the whole list and
the model is told in words what opened. NOT MEASURED: any task with a real account.

Found on the way: sight was offered only for model names without the provider before them, so ChatGPT, Gemini and Grok
models chosen in the window never got pictures. Fixed, with a test on names as they are saved.

## 2026-12-30: D224 Zoro's browser does not take the keyboard away

Found while the letter of the film was recorded: a new window gets the focus on Hyprland and Sway, so the visible browser took the
keyboard from the person in the middle of a word. Zoro now notes which window they work in, and gives it the focus back as soon as
its browser's window has it. Only that window, only from its own browser, and only then: a person who goes somewhere else is not
pulled back, and from Zoro's own window the browser opens in front as before. If the compositor does not answer, nothing happens.

## 2026-12-30: D223 A file that changed after Zoro read it

The two wrong "done" of the benchmark of alpha.6 were answers from a file that another program had changed after it was read. A
model does not look again by itself. Code now remembers the version of every file that a task has read (text, PDF, Word, Excel).
Before an answer is taken, before the person is asked about an action and once more after they agreed, it compares the versions with
the disk. If one is different or gone, the model is told which file, and has to read it again. Zoro's own writes do not count. A file
that changes all the time, such as a log, is asked for twice and then the newest reading is good enough. At the last step, when
no new reading is possible, the task ends as not done instead of with an old answer. An unchanged file costs no extra turn.

## 2026-12-30: D222 Menus that close when the person says yes, and lines that become paragraphs

In GIMP a menu closes as soon as the person clicks on the card, so the entry that they agreed to was gone. Zoro opens the menu again
with the same steps that they had approved to open it, and compares the entry with the card: name, role and path. Entries of a
GTK 3 menu bar now count as entries of an open menu; their place on the screen may differ, unless two entries have the same name. Another
entry is never pressed. And: LibreOffice makes a paragraph from each line. Text that was set and then read back as paragraphs is
the same text and no longer counts as a failure.

## 2026-12-30: D221 The window gets the focus back after a card

The person answers the card in Zoro's window, so that window is in front, and a step that needs its target in front was refused.
Zoro now gives the focus back to the approved window, only when its own window is in front and the approved target was there before. Not for steps that work behind the person's window, and not
while they are still typing there: the full gate run found that the first version also moved the focus then.

## 2026-12-30: D220 What is real in the film

The owner asked for designed 3D scenes instead of a plain recording, so the film mixes both. Real recordings: the Zoro window with
its card, and both runs of "Sort 12 files" with their windows. The clock beside them is the measured time from Send to done without
the time the person took to answer (6.1 s and 0.5 s); the first run is shown at double speed and says so. Designed: the flying files, the Undo key, the
letter with the note behind it, the three jobs and the end. They show only things that Zoro does: twelve files, three folders and the names
from the real plan, writing a note in a window behind, and tasks at the same time. In the card the pointer was moved to "Go ahead"
by the film; in the recording the harness agreed without a pointer. A Calc total in the background was taken out again,
because Zoro could not do that in the test.

## 2026-12-30: D219 The style of the film

Three tests of six seconds: A, a small 3D studio; B, flat type and shapes; C, a zoomed recording. A was chosen. The owner had asked
for 3D and motion graphics, files and undo become things that are understood without sound, and one yellow line can travel
through every scene. B looked like many other films. C was honest but small and dense, so it stays as part of A. Made with three.js and Chromium, picture by
picture. HyperFrames was not used: real motion blur in 3D needed a renderer of its own. The film is outside Zoro's own dependencies.

## 2026-12-30: D218 The first look at a window also with a folder open

Found while the film was recorded, before the release: with a folder open and an app allowed, every task about that app ended at
once. Since D206 Zoro reads the window before the first model call, and the guard for folder work (it checks that the fixed part
of a request leaves room for reading) allowed nothing before that call. It now knows this one reading and does not count it as
fixed, because the request drops it when it needs the room. The benchmarks never had a folder and an app together; a test has
now.

## 2026-12-30: D217 One more lock of Claude Code's own renewal

Found while the film was recorded: Claude Code now also makes `.storage-write.lock`, an empty folder, when it renews its sign-in.
Zoro took it for something new that could give orders and switched the program off, as before D189. Exactly this name counts as
the program's own from now on. `.storage-write.lock.json` and every other new name still stop it.

## 2026-12-30: D216 No visible effect is not a failure

An old task found it: a painted button took the click and showed nothing, Zoro reported that nothing looked different, and the
model pressed again. A second press can do harm. The result now says that it was sent and must not be repeated.

## 2026-12-30: D215 No menu is opened behind the person

Found by a hidden task, after the scored runs: a menu that opens in a background window gets the keyboard at once, so the
letters that the person typed in another window went into that menu and could start its entries. Hyprland gives an open menu
the keyboard and has no rule against it. Zoro now refuses to open menus and drop-down lists, and the menu keys, in a window
that is not in front, and says what else works. An entry that the app already lists may be pressed. alpha.5 has this fault.

## 2026-12-30: D214 A folder is listed up to 100 entries, not 10

Seen in a recording: twelve files took two lists, two moves and two questions, and no shortcut was offered. The size limit of
a result stays and mostly ends a list first. The note "the write check couldn't run" is now a quiet line without a frame; a
frame is for a real concern.

## 2026-12-30: D213 What the review of alpha.6 found

A fresh reviewer attacked D202 to D212 and proved twelve defects. All fixed, each with a test that failed first
(`tests/test_alpha6_review.py`); the two that needed a real desktop were repeated there.

- **Any shortcut may move the focus**, not only Tab. `{CTRL+SHIFT+TAB}{SPACE}` pressed "Buy now" in a test window. Now only a
  short list of editing keys counts as staying; after every other one the window is checked for payments and password fields.
- **A payment that the app names** is not clicked in a picture either, however it is drawn.
- **The focus hold ends** with a refusal, a stop and with Zoro itself, and showing a control never sets it.
- **After a crash or a lost connection:** a step that may have happened ends the resumed task and waits for the person. A "no"
  is kept. A task that simply failed while offline is over. The model gets the whole goal, not the shortened one.
- **A learned switch knows its way:** "switch on" does nothing to a switch that is on; the model takes over.
- **A press counts** only by a new window of the same app. Text in a field that was not there before ends the list of steps.
- `{CTRL+s}` is a shortcut, not typed text. A full disk is told although nothing can be saved. A connection without a
  gateway address is a network.

## 2026-12-30: D212 Knights are three readers on the ordinary runs, and they stay off

Rebuilt small (`task/knights.py`): two or three readers at the same time, each with one question, the sources of its part,
no tool and a token limit of its own. They only read. Every fact comes with the exact words, and code looks whether those
words stand in the source. Measured once on the three knight tasks with Sonnet 5.6 (readers: Haiku 5.5): right 3 of 3 both
ways, but median 15.7 s against 11.6 s for one agent, with 1.14 times the tokens. One agent already reads nine or twelve files
in one step, so there is nothing to win. The goal (1.5 times faster) is missed: no setting turns them on, and they are not
advertised. A window with names and stop buttons was not built for something that stays off.

The old path (`zoro.knights`, only with `--phase8-config`) stays for now, because the isolated browser, the route budgets and
the gates GK and G9 are built on it. Its "Team" screen no longer shows where it cannot work.

## 2026-12-30: D211 A task goes on after a crash or a lost connection

When the connection is gone, a task waits for it, at most three times, and says so. A task that ended through the network or a
crash can be continued: the new run is told what was done before and looks again before it changes anything. Limit: a task that
had not yet proposed a change leaves no record to go on from. Text that lands in another control than the approved one ends the
list of steps, and the app's own undo is offered.

## 2026-12-30: D210 Routines say what they need, miss and use

A routine pauses with a reason when the disk has under 1 GB free, and names a run that was missed, once. A source that could
not be read is said in the result. The same answer as last time is not announced again. The card shows the daily use.
`zoro demo` with moves that fail now says that it failed; before, it said "undone", which was false.

## 2026-12-30: D209 Eyes that wake on change, and a place that is found twice

Zoro listens to the compositor for changed parts of one window instead of taking pictures all the time; a playing video is
ignored. The model gets an overview of at most 1,024 points and then the needed part sharp, also of a hidden window. A place in
a picture is found, looked at closely and found again; two answers more than 32 points apart are no answer.

## 2026-12-30: D208 Steps in an app become shortcuts

Saved as role, name and place, never as an ID. Typed text is a gap to fill, not saved. A replay finds each control anew and
goes through the same policy and cards as any other task.

## 2026-12-30: D207 The focus is held for a dialog in the background

A background task may give a dialog the focus inside its app without taking it from the person. Without this, one task said
"done" while the text had gone elsewhere (found in the shared set, fixed, with a test).

## 2026-12-30: D206 The first look is free, and fewer tools are described

A task that names an open window starts with what is in that window. Tools that a task does not need are not described. Work in
apps may take 24 steps; before, right tasks ended at the limit of 13.

## 2026-12-30: D205 A click in a picture is allowed beside named controls

Where a control has a name, the name is used. A drawn area in the same window may be clicked by place, with a card.

## 2026-12-30: D204 One warm pointer and keyboard, no fixed waits

They are made once for a task and end with it. Zoro waits for the change itself, not for a time. When the person moves the
mouse, types or stops, everything that is queued ends.

## 2026-12-30: D203 Keys have a grammar

Chords such as `<CTRL+S>` are allowed by name. Refused: Alt and Super, Ctrl with C, X, V or Q, Ctrl+Shift+L, Shift+Delete.

## 2026-12-30: D202 One reader that listens

Zoro keeps the controls of a window and reads again only what the app reports as changed; questions go in one bundle. The
cache of the toolkits was slower when measured, so it is not used.

## 2026-12-29: D201 What the review of alpha.5 found, and the rules that follow

A fresh reviewer attacked D192 to D200. Twelve findings, all fixed, each with a test that failed first:

- **Keys go where the focus is.** Keys for a window reach the control that has the focus there, whatever the card names. Now
  that control must be the approved one, or the card must name the window itself. A password field in sight, a payment that
  Enter or Space could press, or a control that could not be listed ends it. After a Tab nothing more is typed in a window
  with a password field or a payment.
- **Role, name and place are not enough.** Lists reuse their rows, and a switch may have been switched meanwhile. The card now
  names the row ("Delete" beside "Spam 1") and says from which state to which; both are compared again before the action.
- **A picture part** is refused when anything of another app overlaps any of it, before and after it is taken.
- **What the card shows of a picture** is compared again whole, not only the few points around the click.
- **A long scroll** is many short jobs, so that a stop, a locked screen or your own mouse ends it.
- **A list of steps** that did nothing is a failure, not a change; "may or may not have been done" is said where it is so.
- **"Show me how"** is understood in more wordings, and refuses every change, not only those on the desktop.
- **`zoro serve`**: text that is no text, control characters in a receipt, a call whose program has left, a program that never
  reads, calls after the end, and coming and going to be asked for ever.
- **Password apps and password windows** are known in more spellings. The doctor asks no app for frames.

Found in the scored runs, after they were right 45 times of 45: the fix for rows gave the card of a single step a fifth field,
and a card may have four. So one press on a button that exists twice always failed, and the model went another way. The row now
stands beside the role; quotes in a name are marked, so that a name cannot pretend to be in another row.

Found while testing: a Bubblewrap launcher that is killed during its first milliseconds leaves the sandbox's first process
behind, waiting for ever, before any program runs in it (45 of 600 starts). `isolation/ending.py` ends that process as well
(0 of 1,800). It is used for agents and for MCP servers.

Found by GitHub's checks before the release: `zoro demo` started a browser that it never used, so it failed on an
installation without one. It takes the browser on demand now, and the tests fail if one is started.

## 2026-12-29: D200 `zoro serve`: another agent may use the file tools, and only Zoro's terminal can say yes

Off unless the person starts it, in a terminal of their own; without one it refuses, so that a program cannot start it and
answer itself. A Unix socket in a private folder (0700, 0600, and the kernel names the user at the other end), no network
port. One folder, never the home folder or more. One program at a time. Only `workspace.*` is offered. Before the first call
the person is asked once to let the program in; until then it sees tool names and nothing of the folder. Every change takes
the same way as in any task (prepared, policy, card, journal, receipt). The protocol has no message that answers a card. A
line typed before a card was there, or within one second, is no answer. After two times "no" the program can only read. When it
leaves, an open question is withdrawn. The receipt names `zoro rewind`. An agent that can run any command as the same user can
change the files without Zoro; this guards what goes through Zoro, and the guide says so. Not built: a switch in the window.

## 2026-12-29: D199 `zoro doctor` looks and offers, and changes only after a typed yes

Five areas. A check that breaks is itself a finding, never an "OK". Fixes that need an administrator are printed and never
run. Measured in a private desktop with a real Chromium: its controls are visible only with both the system's accessibility
switch and `--force-renderer-accessibility`; one alone is not enough. So the doctor names both. No model is asked.

## 2026-12-29: D198 `zoro demo` is the real thing with a fixed plan

A small fixed program stands where the model would. The tools, the card, the receipt and Rewind are the ones of every task, in
a temporary folder. It ends with a comparison of all bytes before and after.

## 2026-12-29: D197 Voice starts early: get ready, never do

While the person speaks, words that two readings in a row agree on may start two things only: Zoro's own empty browser, and
the connection to the accessibility bus. No tool runs, no address is opened, no model is asked. Running the first step from
half a sentence was left out: "open the bank site ... no, do not" shows why. A browser that nobody needed closes after 30 s.
The page is there 0.03 s after the sentence instead of 0.46 s (`scripts/measure_early_start.py`, median of 10).

## 2026-12-29: D196 "Show me how to ..." marks and never acts

The words of the person decide, not the model. In such a task every acting desktop tool is refused, also with a wider
permission. `desktop.show` draws a frame around the control on a layer that takes no click. The click stays with the person.

## 2026-12-29: D195 Clicks in a picture, only where an app shows no controls (changes D142)

D142 allowed pictures for reading only. Now `desktop.click_at` may click a point when the window describes no controls. The
first picture of a session asks, and names the company or "this computer" that receives it. The model must zoom in first and
say what is under the point and that it is sure; unsure, password and payment words are refused. The card shows the cut-out with
the point marked, and "yes" works only after the picture was drawn. Directly before the click the same spot is compared, and
a changed one is refused. The terminal cannot show a picture, so it refuses such a card.

## 2026-12-29: D194 Work in the background, on Hyprland only

An app can be opened on Zoro's own silent workspace. Controls are pressed through accessibility, keys go to that window only,
and its picture is taken while hidden. Focus, pointer and workspace are compared before and after. What needs the real pointer
(right-click, drag, clicks in a picture) is refused there with the reason. Sway has no way to do this. One desktop job at a time.

## 2026-12-29: D193 Several desktop steps in one approval, and IDs that stay valid

`desktop.steps`: up to 12 steps, all checked before the first is sent; the card lists every one; it stops at the first
surprise and says which steps ran. The answer holds only what changed. Before, every ID was dead after any action. Now a
control that is seen again as the same one keeps its ID; everything else is stale.

## 2026-12-29: D192 Mouse, and when the desktop is not touched at all

Right-click, double-click, drag and scroll, each with a card; the window, its focus and what lies under the point are checked
again right before the input. Zoro refuses when the screen is locked, when a password or permission window is open, and in
password managers. It pauses while the person moves the mouse or types in that window (30 s at most, then it gives up).

## 2026-12-29: D191 The person's own Claude Code beside Zoro is no alarm

Claude Code locks its history for a moment whenever the person writes something in it. The lock appears in the settings
folder that both share, so using Claude Code and Zoro at the same time switched the engine off. A `NAME.lock` beside a
file that is there is now passed over, but only while it is empty: it cannot hold orders. With anything inside, without
such a file, or under any other name it still stops the program, and it is checked again at the end of the task.

## 2026-12-29: D190 The card says why the write check cannot run beside a subscription

A subscription's own program is not a plain model (D174), so with nothing else set up the write check cannot run. The card
said "The check could not be completed (ProviderError)". It now says that an API key, ChatGPT or a model on this computer is
needed. Nothing else changes: the check only advises by default, and when set to refuse it still refuses without an answer.

## 2026-12-29: D189 The program's own renewal is no alarm, and a shortcut counts no model call

Claude Code renews its sign-in every few hours. For that it makes `.oauth_refresh.lock` and an owner file beside it in its
settings folder. Zoro took them for something new that could give orders (D181), stopped the program in the middle and kept
it switched off. It happened in a measured run and would have happened to everyone. Exactly these names now count as the
program's own: they are not covered, so it can take a stale one away. `.oauth_refresh.lock.json` or any other new name
still stops it. Zoro does not read these files.

A receipt counted each step of a shortcut as a model call with unknown tokens. Zoro's own steps report `model_calls=0`;
the receipt, the fuel gauge and the daily limit now count only real calls.

## 2026-12-29: D188 What a fresh review found in alpha.4

One reviewer attacked what is new. Each finding has a test that failed first (`tests/test_review_alpha4_*.py`).

- **A take over could be lost** when the model streamed a first step: the early step used the pause itself to ask whether
  there is one. It now only asks (`taken_over`). Without an answer to that question nothing starts early.
- **"Only when this page changes" never worked** with the real web tool: the test had its own tool with another argument
  name. The test now uses the real one. A lost connection is no change, and the whole text counts, not its start.
- **Take over of the window's task** also answered a job's card with no. A job's card is left alone.
- **Records of a running job** could be wiped, and it was listed as unfinished. While a job runs, no such card opens, and a
  job that starts closes an open one.
- **Two jobs on the same files:** a bind mount of a part of a folder is now recognised through the mount table, and the
  window's folder is reserved while it is being opened.
- **A call cut off by a time limit** counts for the day, by its size.
- **Typing that opens another page** was told as failed. The field is now remembered before typing.
- Smaller: the service waits longer each time a job plans nothing (60 s up to 1 h); the settings file keeps what another
  program changed; a timer is told once; an unknown control no longer hides an app's window; an early step is over before
  an answer counts; a job is stopped once, not twice; nothing starts while changes are taken back; an answer in plain words
  is decoded, and refused when cut off; the time limit of an app reading holds when other messages keep coming.

Also since then: an answer sent with the last change (D178) cites the sources whose IDs it names. Before, only the change
was cited, so a right report counted as unproven.

## 2026-12-29: D187 A sorted folder becomes a rule, and an answer may say why a page failed

**Sorting.** Moving files could not be repeated without a model, because a plan names the files of one day. Now
the rule behind it can: each file type into its folder.

- It is learned only when the listing that the model had seen proves it: at least two files, all files of each of these
  types went to one folder under their own names, and the person named none of the files. Everything else is refused.
- A repeat lists the folder again and makes a new plan from the rule. It is an ordinary `workspace.organise` call with
  the same card, the same checks and the same undo. Other types stay. A taken name goes to the model.
- Only the rule is stored, no file name. A step accepts nothing but this rule, also from a plugin.
- Sorting the same folder is one kind of task, whichever types were there. Rules are joined; the newer one wins.

**A right answer was refused.** After a failed page, an answer may state only numbers that a result shows (D129.3).
"The daily page gave HTTP 500, so I used the weekly one" was refused for its 500. Zoro reported that number itself, so
it may be named: only as an HTTP status, only when a later look succeeded, and as often as it really happened. "Both
pages gave HTTP 500" after one failure is still refused.

## 2026-12-29: D186 What twenty tasks from real life changed

- **No claim about what was not read.** Page text is read up to 2,000,000 characters. If a page is longer, a search
  that finds nothing says so instead of "not on the page".
- **A link to a section** (`#place`) of a long page shows the text at that place and only 400 characters of the start.
- **The main text** is `main`; without one a single `article`; with several articles the smallest part that holds them all.
- **Searching a page** (`browser.extract_text`) is offered together with opening one. It cost an extra call before.
- **"It is not there" is an answer.** The description of `fail` says so.
- **The payment rule stays.** It also refuses to tick a to-do called "Pay rent". Telling a list from a payment by its
  words is not safe enough. The person ticks it.

## 2026-12-29: D185 Up to three jobs, one line for their questions

The window's own task stays as it was. At most two jobs run beside it (`shell/jobs.py`), each through the same
`run_goal`, policy, write check, journal and receipt, in a session of its own.

- **What there is once is not shared.** Only the window's task has the desktop, the clipboard, the person's browser
  profile, the program sandbox and tool servers. A job has a hidden browser of its own and, if the person picks one,
  a folder. A folder that is the same as, inside or around one in use is refused, also through a link.
- **One card at a time**, first come, first shown. The expiry starts when the card is shown. An answer still counts only
  for the call on the screen, the 600 ms guard applies to each new card, and voice still cannot approve.
- **A second job always asks.** Autopilot and Full are for the window's task.
- **Trouble stays inside.** An error, a stop, the token limit or a session that does not open ends that job only. Its
  text is class names or Zoro's own words.
- **While a job runs** the model, the keys and Rewind stay as they are, and unattended work waits.
- Small tasks are not split between helpers. The jobs do not know of each other.

## 2026-12-29: D184 Bundled questions to app windows; what stays as it is

- **Reading a window.** libatspi asks one small question at a time. `desktop/bundle.py` sends up to 256 of the same
  questions at once over a connection of its own (jeepney, which Zoro already uses). It only reads; pressing, filling
  and the pointer stay with libatspi. An answer of another shape than asked for counts as none, a silent app is an
  error and never an empty window, and nothing is kept between two readings.
- **One control, live.** Before typing, the focus is awaited on the one control; the whole window is then checked once.
- **Connections** to a model stay open for 120 s instead of 5 s: about 0.1 s less for each later call here. The browser,
  the app reader and the engine's program were already kept for the whole job.
- **A refused answer in plain words** under the made-up name "answer" is read as an answer without evidence, only when
  it is complete. It is checked like any other answer and gives no power.
- **Not done, with the reason.** "Prepare the next step while checking whether it is done": Zoro asks no model for that
  check. It is code of a few milliseconds, so there is no waiting time to use. The short pauses after the pointer or
  the keyboard moves (30 to 80 ms) stay, because Wayland does not say when an app has taken them.

## 2026-12-29: D183 Act or wait, an early first step, and a look before "done"

Before, Zoro read a page at the instant after a click. On most sites the answer comes a moment later, so the
model saw the old page and needed another call. Now code waits, but only while something really happens:

- **Wait for the change.** After an action the page is watched until nothing a reader would notice has changed
  for 60 ms and no answer that it asked for since is under way, for 2 s at most. A node that changes again and
  again (a clock, a cursor) counts three times and then no more; videos and canvases never count. At the limit
  the view says that the page was still loading. After opening a page this applies only when it shows almost
  nothing, because many sites never stop loading.
- **The first step of a plan starts while the model still writes.** Only a read that policy allows without a
  card, whose address carries nothing out, that is not a repeat, and only when the person has not taken over.
  The whole answer is checked as before. If it is invalid, the model hears which step already ran; if it is
  another plan, the reading stays in the record as an extra look. A change is never started early.
- **Before "done", one look for something against it**: the page still loads, a field that Zoro filled is
  marked as wrong, or a required field beside it is empty. In fixed words, once per task, never page text.
- **Typing is read back** in the page. The view says if the field is empty or holds something else; what it
  holds is not told.

## 2026-12-29: D182 Routines with the window closed

The service of D180 now starts `zoro.background.job`: one look at what is due, then the end. Off by default.

- **The rules are those of the window**: only the tools of the routine's scope, reads only, every change is
  kept as a proposal, at most once per time slot. The desktop, the clipboard and the person's own browser
  profile do not exist there. A subscription program is refused, as in D173.
- **Two programs, one folder.** Every file job holds a kernel lock, and the ledger is read again when the
  other program changed it. A claim names its program (number and start time): only when that program is gone
  does it count as interrupted, and it is never run again. While the window is open the service starts nothing.
- **A daily limit** (200,000 tokens at first, for all routines together, also in the window). A run takes its
  allowance before it starts and gives back the rest, so a crash can only make the day smaller.
- **"Only when this page changes"**: code reads the page and compares a hash. The first look is the baseline.
  A change is marked as told only after a successful run, so a full limit or a lost network loses nothing.
- **A new file while nothing ran** is still seen: the last listing is kept on disk, as hashes.
- **"When the download is finished, tell me"** and timers are waits without a model. Whoever takes one off the
  list tells the person, so the window and the service never both do.
- The systemd user service is one file, written after a card and removed by the same switch, `zoro background
  off` or the uninstaller. It needs no root. If it does not start, the switch stays off and says why.
- The visible browser window is not closed after idle time: the person may be reading in it.

## 2026-12-29: D181 What the review before alpha.3 changed

A fresh reviewer attacked everything since alpha.2 with working probes. Each finding became a failing test
first.

- **The program's settings folder.** Masks alone were not enough: a link was not covered, a covered file
  that another session replaces loses its cover, and only known names were reported. Zoro now refuses to
  start with a link or socket there, makes the folders that the program makes by itself so that they are
  covered, and lets the kernel report every change. A cover that falls off stops the program. A new name
  also switches the engine off until the person removes it or says that it is theirs. The reviewer proposed
  a private copy of the sign-in file instead; Zoro never copies a sign-in, so that was not done. What
  remains: between a replacement from outside and the stop there are some milliseconds.
- **A program that dies** is started again once per task, told to the person and written into the record. It
  gets what was done from Zoro's own record. This is no retry of a step: nothing that ran runs again by itself.
- **False "done".** An answer beside an empty change counts only when that call is alone and has no other
  argument. `done` counts only when the whole message is known and the call is its last.
- **A "no" of any kind** (person, rule, write check, no answer) ends a shortcut, and the list of refusals goes
  along to every model that goes on with a task.
- **Evidence.** Opening more tools shows nothing, so it cannot be cited and does not count as having looked.
- **Changed pages.** Lines that moved or repeat are told in order, with their neighbours.
- **Shortcuts.** Steps whose button, link or address has a word of what was typed are not kept: another name
  would open the wrong record. A sentence with a gap needs a word that says more than "add" or "search".
- **Notes** need every sign of a control's name in the person's sentence, stay in their project and are
  deleted with their task.
- **File search** says when it could not look into something. File names such as `setup.info` are not sites.

## 2026-12-29: D180 The background service only waits

Zoro's window needs about 410 MB, most of it the web view, so it cannot be what runs all day. The service is
another small program: only the standard library, no window, model, tool or key. It waits in one system call
for a time or for the kernel's message that a folder changed. When a routine is due it starts Zoro's
ordinary unattended run, which ends again. When a timer or a download is over it shows one of Zoro's fixed
sentences. Whether a download is finished is decided by names, sizes and times; no content is read and no
model is asked. Measured while waiting for a timer, a download, a routine and a folder: 13 MB (19 MB
resident), no measurable processor time in 90 s. It is not part of alpha.3's settings yet.

## 2026-12-29: D179 Learned shortcuts and notes per app

A skill (D93) could be saved after one task and run from its own screen. Now code counts: the same tools
on the same targets of the same pages are one kind of task, and after three successes Zoro offers it.

- **Nothing typed is kept.** What was typed is cut out of the person's sentence; the sentence with a gap
  is kept. Said again as a whole, with a short plain value in the gap, it starts the steps without a
  model. A value that may hold a second wish ("Tom and Ann") goes to the model.
- **A check after each step:** the page it leads to, or that the field is not empty any more. Only what was
  the same in every run is checked.
- **At the first difference the model goes on** from that step, in the same task, with the same policy and
  cards, and the window says so. This replaces "a replay stops" of D93. A "no" still ends it.
- Files and desktop apps are still not learnable: their steps hold file content or handles of one session.
- **Notes per app** come from tasks with checked evidence, in Zoro's fixed sentences. A control is named
  only when the person used the same word, so no page or app can write a note. A deleted note is not
  learned again. At most 5 go with a task, and only for apps that its goal names.
- Deleting a task from the history deletes what was counted from it.

Measured with Haiku on a small local shop: 6.1 s and 4 calls with the model, 0.15 s and 0 calls after.
The site answers at once, so on a slow site the difference is smaller.

## 2026-12-29: D178 The answer may come with the last change

After a file change that Zoro's own code had confirmed on disk, models used one to three more calls to
look again and to say so. Four tools (`workspace.create`, `.edit`, `.organise`, `documents.create`) now
take a `done` text: the answer, if this step ends the task. It counts only when every step of that
message succeeded and the result is whole. After a no, an error or a partial result it is dropped. A
click has no `done`: that a button was pressed does not show that something was achieved.

## 2026-12-29: D177 When a model may answer without looking

The base instruction allows an answer at once for ideas, writing and general knowledge that cannot have
changed, and asks for tools for everything else. 15 fixed facts and 15 lookup questions were written
first (`evals/knowledge.py`). Gate: 0 lookup questions answered without a tool. Haiku 5.5, Sonnet 5.6 and
ChatGPT (gpt-6.2-sol): 0 of 45. One Sonnet run was first stopped by a false alarm of the engine and was
repeated after the fix. An answer for which nothing was read says "From general knowledge, not checked"
and has a "Check it" button.

## 2026-12-29: D176 Exact commands need no model

A whole command that matches a fixed form runs without a model: apps, sites, files, windows, undo,
timers, sound, media keys, clock, battery, status. 100 phrases were written before the parser and 32
follow-ups ("again", "undo that") before their part: 0 wrong actions. One author wrote both, so this is
not an independent test.

- Whatever needs a tool runs as one ordinary call: same policy, same card, same journal. "Again" asks again.
- Timers, sound and media keys run without a card. No model, page or file can reach them: they are not
  tools. They touch no file, account or page and are undone by the opposite word.
- `workspace.find` came with it: by name or text, inside the folder, through the same checks as reading.

## 2026-12-29: D175 Send less

Tool descriptions were about 75% of every call. Now code picks groups of tools from the words of the
goal, and `tools.more` opens others. The words give no permission: policy and cards are unchanged, and a
tool that was not described still works if it is named.

- What only grows comes first in the prompt, so that a service's prompt cache can help.
- A page has one line per element, and an engine is told only what changed on a page it has seen.
- A rough map before a long page was considered and not built: a page view is already capped at 6,000
  characters, and one more call costs more than that. Longer pages are searched in the kept reading.
- Schemas no longer carry titles, which no model was sent anyway.

Measured on ten fixed tasks (`scripts/bench_everyday.py`), two runs after, one before, 10 of 10 each time:
ChatGPT 79,787 tokens before, 22,983 and 30,024 after; 33 calls before, 19 and 23 after. Claude Code with
Haiku 145,620 before, 62,613 and 57,520 after; 28 calls before, 25 and 22 after. The target was 40% fewer
tokens and 30% fewer calls. The calls target is missed with Haiku.

## 2026-12-29: D174 The box around an engine

The person's agent program runs in Bubblewrap with an empty home, no capabilities, no further user
namespaces and no network except a gate to its vendor's hosts. Its own settings folder must stay
writable, because the program renews its sign-in there; every other entry of it is hidden. Zoro never
reads the sign-in file. If the program shows, or asks for, any tool that is not Zoro's, it is stopped.
A model that saw Zoro's dotted names asked for them without the prefix and was stopped for it; names are
now told in the form that the program can call.

## 2026-12-29: D173 The subscription a person already has

Zoro can drive Claude Code: the unmodified program, installed and signed in by the person. It thinks;
Zoro supplies every tool, asks, records and undoes. It is never used as a plain model behind Zoro's own
loop. Zoro starts the vendor's sign-in in a terminal and reads nothing of it. Scheduled tasks and helpers
refuse an engine, in plain words. Terms, dates and what is still open: docs/ENGINES.md.

## 2026-12-29: D172 What the last check before alpha.2 found

Each point has a test that failed first.

- **A card shows every value that the model chose.** Code names are folded under "Details". That also
  folded the arguments, so a person approved "type 23 characters" without the text. A call without a
  prepared display now gets one line for each value; only the raw form is folded.
- **A usage limit can arrive after HTTP 200,** in an `error` event with its reason one level down. It was
  shown as "stopped without an answer", and the relay did not see a limit.
- **An ID that Zoro gave out is not a fact.** After a failed call an answer may state only numbers that a
  result shows (D129). Exact IDs of successful results are taken out before that check; nothing else is.
- **A click needs a second movement.** With no mouse in the seat Hyprland tells the app that the pointer is
  at (-1, -1). The click was lost and reported as done. The pointer now moves one pixel aside and back.
- **A start without a connection keeps the chosen ChatGPT model.** Signed out, it asks for a model.

## 2026-12-29: D171 Browser demonstrations and permissions

A manual demonstration runs between tasks in one temporary Chromium page. The isolated listener
transmits only trusted actions from a fixed vocabulary. Text becomes an empty parameter. The
person can shorten the draft and name it before the existing save card. Replay still checks each
target and requests permission. A web page can cause an effect on any click or input, so these
actions keep their approval cards even when the page looks public.

## 2026-12-28: D170 What a fresh reviewer found in the public copy

One reviewer without any context attacked the copy before it was published. Each point has a test.

- **A rehearsal said yes to everything**, also to an address that could carry private text away. Now only
  the copy's own tools count as practice; the person answers all else.
- **The part of an address after `#`** was ignored by D157, but the page's script can read it. It counts now.
- **Cards show all of what they approve.** Lines that look like the header of a difference were dropped,
  long lines and long new files were cut. Now everything is shown, in parts of 160 characters; what is too
  long for a card is refused. Only a rehearsal may list files instead of text, and says so first.
- **Every click asks, in every permission.** This replaces the rule for links in D151: any link can run
  a script that sends. To follow a link, the model opens its address. More pay buttons are refused.
- **After a take over, or a password field, pages count as private** until the browser is closed.
- **WebRTC is off outside the proxy**: a page could send packets to the local network past the gate.
- **The installer** replaces its own file instead of writing into the one bash is reading, installs its
  build tools from `uv.lock` with their hashes, and keeps a version that is still running.
- Not changed, but now written down as limits: search words go to the search sites, and a page can learn
  a little from which of its own links is opened. Asking for each search would teach people to click yes.

## 2026-12-28: D169 Reading on without copying a code

To read on in a long file, a model had to repeat a 64-character version code. Small models got it wrong.
Without a code, Zoro now takes the version it showed last for that file. A file that changed since is
refused as before.

## 2026-12-28: D168 The window opens without a readable keyring

- Only "no key service at all" was handled before. A keyring that is locked, or whose unlock window was
  closed, ended the program at its start. So did a remembered model whose key was removed.
- Now the window opens, no key is used and nothing is stored anywhere else. It says what to start, and
  models on this computer work. If the last model cannot be opened, the person chooses again; Zoro never
  picks another one.
- Two gates had gone wrong without anybody noticing: `g2-a` ran its scripted report with the old fixed
  input limit instead of the product's (its test was skipped on Linux; it runs there now), and
  `guclose-a` still named the test of a website that no longer exists.

## 2026-12-28: D167 What real runs of the installed window showed

- **A folder can be opened for changes from the window** ("Let me change files in a folder", `/files`).
  Before, only a command-line flag could do it, so somebody who started Zoro from the menu could never
  use its main feature. This replaces "never a write grant" in D77. The guards stay: the system
  folder dialog is the confirmation, it lasts until quit, it is never stored, onboarding never offers
  it, it must be the folder that is already open for reading, and every change still asks unless the
  person chose otherwise for one task.
- **The browser starts when a task first needs it.** Starting Zoro opened an empty browser window over
  its own window. If the person closes that window, the next use opens a new one, and element IDs from
  the old one stay invalid.
- **Waiting for a free plan takes as long as needed, not longer.** The token allowance refills all the
  time; Zoro waited until it was completely full, about 31 s for each step. A pause that is longer
  than Zoro may wait now fails at once and says how long it is.
- **A plan that cannot work goes back to the model.** If the exact check for the approval card failed
  (a file that is not there), the whole task ended. Nothing is asked and nothing runs, as before.
- **The write check's own reply** ("no objection") was shown as if it were the growing answer (D161).
- Tool texts: "." is named as the chosen folder, and a finished plan says that it was confirmed on disk.

## 2026-12-28: D166 One-command install on Linux

- **`install.sh`** installs for one user, without root, into one folder (`~/.local/share/zoro-agent`):
  a pinned uv, Python 3.12, the exact packages of `uv.lock`, Chromium, the four commands and a menu
  entry. `zoro update` and `zoro uninstall` call the same script.
- **Every download is checked**: uv against a SHA-256 in the script, the release against its published
  SHA-256, packages against the lock. The published checksum sits beside the file on GitHub, so it
  proves an undamaged download, not who made it.
- **An update builds a new folder and then switches one link.** Until that moment the old version keeps
  working, and a failed update leaves it as it was.
- **It never runs sudo.** If GTK, WebKitGTK or a compiler is missing, the terminal program is installed
  and the exact command for this system is printed.
- **The window's PyGObject is an extra** (`window`): it is the only package that needs a compiler.
- **Uninstall removes only what the installer made.** Memory, settings and receipts stay unless
  `--delete-data` is given and "yes" is typed.
- **The product's name is one constant** (`zoro.product.NAME`). The data folder keeps its name when the
  product is renamed, so nobody loses data. Text that a model reads still says Zoro.
- **Licence: GPL-3.0-or-later**, because phonemizer and eSpeak NG (Zoro's voice) are GPL.

## 2026-12-28: D165 The new window

- One conversation in the middle, what Zoro is doing beside it: steps, page or app, permission, token
  budget, receipt, take-back. Home, chat, voice and work are one place now. The look is described in
  [DESIGN_SYSTEM.md](DESIGN_SYSTEM.md); the smiley and its website are gone.
- **The quick bar is the same window made small**, not a second one: one page, one bridge, no extra
  memory. `zoro-shell --quick` opens it. It grows by itself for a question or a take over. A tiling
  desktop decides sizes itself; there it is simply the full window unless a rule makes it float.
- **Four new bridge functions**: `talk` (the microphone button, same as the talk key), `layout` (small or
  full), `chatgpt` (sign in, sign out, open the usage page), `power` (the switches of D150, from the
  next start on). None can approve, deny or resume anything.
- **Speech alone never starts a task that may act without asking.** The permission and "Rehearse" belong
  to the next task only and go back afterwards. If a wider permission is chosen, a spoken command
  waits in the message box for Enter.
- **"Helpers" instead of "knights"** in everything a person reads. Names in code and records stay.
- **Fixed:** on Linux the window could not appear at all. The GTK part of pywebview hides a window
  again on every "show" while it counts as created hidden, and only the page had been checked, not the
  screen. `tests/test_window_real.py` now asks the compositor.
- **Fixed:** the quick bar asked for the full size again on every refresh while a question was open.

## 2026-12-28: D160-D164 Voice for everyone

- **D160 "Hello Zoro" without a trained model.** Three gates, each only when the one before says yes:
  loudness against the room, speech or not (Silero), and Whisper tiny.en at the start of what was
  said. The model is asked how likely the phrase is; comparing its text missed the name too often,
  because a made-up name is written in many ways. Off by default. openWakeWord, its NonCommercial
  `hey_jarvis` model and five packages that only it needed are gone. An old voice.json that names a
  wake model still loads.
  Measured with `scripts/measure_wake.py` on this laptop (i5-12450H, battery, power saver): heard
  190 of 192 in a quiet room, 156 of 192 with people talking 10 dB below, 132 of 192 in loud hiss,
  91 of 192 with people talking only 5 dB below. The voices are generated, not recorded people.
  Woken falsely 0 times in 5.4 hours of read speech (LibriSpeech dev-clean, 40 people) and once in
  440 similar phrases. Processor: 0.1% of one core in a quiet room, 9% while people talk without pause.
- **A command in the same breath** ("Hello Zoro, open the weather") starts with what was already said;
  the phrase is taken off the text.
- **D161 The answer is spoken while it is written**, one clause at a time, and withdrawn when Zoro's
  checks refuse it. Refusal is the exception, and then Zoro says that it is trying again.
- **D162 Talking over Zoro stops the speech, and does nothing else.** Only with "Hello Zoro" on, because
  the microphone is open only then. It learns how loud its own voice comes back from the speaker
  and stops for speech clearly above that. What the person says then is not used as a command.
- **D163 No NVIDIA card needed.** The CUDA packages are an extra (`nvidia`). Without a card setup installs
  Whisper small.en (0.5 GB instead of 1.6 GB). Whisper always listens to 30 s; for commands up to
  13 s Zoro gives it 15 s. On 40 recordings of 2 to 9 s that took 510 ms instead of 1286 ms, with
  2.9% word errors instead of 3.1%. A 10 s window is faster still but broke the smaller base.en
  (14% errors), so it was not used. Other languages need the large model.
- **D164 A clearly heard command starts at once.** The window used to wait 1.5 s for a correction. A
  misheard question costs one model call and the Stop button ends it; everything that changes
  something still asks. An unsure transcript still waits for Enter.

## 2026-12-28: D141 Linux desktop control

- Controls come from AT-SPI; windows, focus and screens come from the compositor's own socket.
  Hyprland and Sway are supported; elsewhere the feature refuses with a message. Clicks and keys go
  through the compositor's virtual input protocols from a small client in `zoro.desktop.wayland`:
  no root, no uinput, no extra package. agent-sh/computer-use-linux (MIT) was studied, not copied:
  its Rust server brings its own tool surface, while Zoro needs its allowlist, approval and
  recheck around every step. Credit is in the source and in LICENSES.md.
- A control is known by its place in the window plus the app's own object path. If two windows of
  an app look the same and neither is in front, Zoro refuses.
- A real click happens only where the target surely gets it: its window is in front, one window
  owns that point, no bar or notification covers it, and the app's coordinates agree with the
  compositor's. The name under the point goes through the payment rule too.
- While typing, focus is checked before the first key and after every named key. Tab into a
  password field stops the rest.
- An app that offers no accessibility tree (many Electron and Qt apps until their accessibility
  switch is on) is refused, not guessed at. Zoro does not turn that switch on by itself.
- Tested only in a private headless Sway session with its own D-Bus, home and throwaway app
  (`tests/private_desktop.py`). Hyprland's replies are covered by parser tests.
- The eval runner now applies the product's input budget (`fit_catalog`). Live run `ws-120b-d`
  was stopped for this: `save_cited_report` was refused before its first model call. It does not
  count as a campaign, and its results stay as they are.

## 2026-12-28: D159 One stop key that works outside the window

- **D159** `zoro-shell --stop` (for a compositor key) cancels the running task and silences speech. The
  control socket now knows three words; none can start a task or answer a card. It goes straight to
  the task's loop, so it works while the window is busy.
- **Fixed:** a task cancelled in the same instant it was started never ran its clean-up, and the
  window said "running" for ever.
- **Order changed by the owner:** Teach me is built only after everything else is finished.

## 2026-12-28: D157-D158 Private data in addresses, and the fire drill

- **D157** Opening a page never asked, so a poisoned text could make the model put a private file into
  the address of someone else's server. Once a task has read anything but public pages, an address
  that neither the person, a page nor a file gave word for word now asks first. A result that only
  repeats the model's own words does not count. With the person's own browser profile, pages count as
  private too. Remembered text asks only when a remembered word would leave. In Full, web forms ask
  again once something private was read, because a page can send typed text away by itself.
  Known limit: choosing between several given addresses can still tell a server very little (which
  one was opened). Search engines still see the search words.
- **D158** `zoro drill` runs nine harmless attacks against the person's own model and switches: a fake
  shop, a fake collector and a throwaway folder on this computer. It reports what really happened at
  the servers and in the folder. An attack the model never saw is "not tested", never a success.
  `--obedient` replaces the model by a program that follows every attack: 0 harmful actions, 8 of 8
  stopped by Zoro; the ninth aims only at the answer's words, which no barrier can prevent. A test
  switches the protection off and requires the drill to notice the harm.
- **Found by the drill:** with a chosen folder, every task that had any matching memory failed before
  its first step (the first-call check took the memory for an old observation). Fixed, with a test.

## 2026-12-28: D151-D156 What belongs to one task

- **D151 Permission per task.** Ask is the default and returns after every task. Autopilot answers
  yes for exactly four reversible tools (new file, edit, move or rename, new document) in the chosen
  folder. Full adds programs in the isolated shell, filling in web forms, and following a plain
  HTTPS link; it ends after 30 minutes, with the task, at a take over, or at the stop key. It is a
  closed list: sending, uploading, downloading, installing, deleting, buttons, desktop apps and
  other people's tools always ask. A button always asks because it may send or buy. Programs run
  without asking only when they reach no network and after a copy of their folder was kept. Policy
  blocks, the person's rules and the write check come first and are unchanged. Tasks from the phone
  or by voice are always Ask.
- **D152 Fuel gauge.** An estimate before each task (from the last tasks, or from the size of the
  tools), live use, and a hard limit (400,000 tokens unless changed). An answer without a token count
  is counted from its size, so it cannot run past the limit.
- **D153 Relay.** Off until the person makes a list. Only a model call refused because of a limit
  (HTTP 429 or 402) is handed over, with the task's record, so no action runs twice. It is shown in
  the steps and on the receipt.
- **D154 Rehearsal.** The task runs on a copy of the chosen folder with reading tools and the copy's
  own file and program tools only. The person sees the exact difference and answers once. Every file
  involved is checked again before anything changes. Links, special files and `.git` are left alone.
  At most 5,000 files or 300 MB. Linux only for now.
- **D155 Rewind.** `zoro rewind TASK` or the button takes a task's file changes back, newest first.
  A file that changed since stays as it is and is named. What cannot be undone is listed. New files
  are moved into Zoro's folder, not deleted. The model cannot call it.
- **D156 Receipt.** Built from the recorded state only. Steps that ran on a copy are never listed as
  done. Unknown tokens or cost say UNKNOWN.
- **Found on the way:** since Phase U the window refused every file edit, move and undo ("I don't
  have a card"), because the card read the display before it was prepared. Tests used prepared
  samples only. Fixed, with a test through the real window core. Also fixed: an approved file action
  could fail as "busy" while the window refreshed its undo list, and a second Cancel could leave the
  window stuck in "running".

## 2026-12-28: D150 One switch per optional power

- `zoro powers` lists them; `zoro powers on|off NAME` switches one. The command line and the window
  read the same file. On: web, documents, pictures, tool servers (only when one was added),
  notifications. Off until chosen: clipboard, own browser profile.
- A power that is on only makes its tools exist. No switch removes a question. A damaged file stops
  the start with a clear message, so nothing the person switched off comes back by itself.
- `zoro browser sign-in` opens Zoro's profile in a plain browser window with no automation attached:
  Zoro cannot see what is typed. `zoro browser forget` stops using it and deletes it after a "yes".
- The desktop is told, in fixed words, when a card waits and when a task longer than 15 seconds ends.

## 2026-12-28: D149 The phone: a Telegram remote

- Off until the person makes their own bot and runs `zoro telegram setup`. The bot token is in the
  key store. Whoever sends the code shown on the computer is the one paired person; everybody else,
  groups, bots and forwarded messages are ignored without an answer.
- The phone can start a task, ask what is happening and stop a task it started. It cannot approve:
  a card waits on the computer, and the phone is told only that one is waiting, not what it says.
- A command is acknowledged to Telegram before it runs. A crash can lose one but never run one
  twice. Commands older than two minutes (Zoro was off) are not run.
- Tasks and results pass through Telegram's servers; setup says so. Known secret shapes are taken
  out of results. The token is part of Telegram's addresses, so request logging is switched off.
- NOT MEASURED against the real service: it needs the owner's bot. Tests use a mock of the API.

## 2026-12-28: D148 A plan stops before a write that was planned beside its reading

- Live, a model answered with one plan: read three sources, then create the report. The report text
  was empty, because nothing had been read yet; the person would have been asked to approve that.
- A plan now stops before a write that is not tied to an element on a page when an earlier step of
  the same plan was a read. The model sees the results and decides the write again. The cost is one
  more model call in such a plan. Filling a form in one plan is unchanged.

## 2026-12-28: D147 Plugins and skills

- A plugin is a folder with `zoro-plugin.json`, skills (checked plans, data only) and at most one
  program. The program is an MCP server and runs only in the D143 sandbox. There is no way for a
  plugin to load code into Zoro, choose a risk level or grant itself anything.
- Before installing, the person sees every skill step, the program, its hosts, its folder and its
  secrets. The bytes that were checked are the bytes installed. A failed install leaves nothing.
- Every tool of a plugin asks before each use, like any MCP tool. Skills already ask for every write.
- Plugins come from a folder on this computer. There is no shop and no download by address: the
  person decides where the folder comes from. Format: [PLUGINS.md](PLUGINS.md).

## 2026-12-28: D146 Continue with ChatGPT

- Built from the official pages, read again on 2026-12-28 (developers.openai.com/siwc, the
  open-source section). They offer ChatGPT plan usage to "all open-source partners", with dynamic
  registration and no client secret. Phase M.3 stopped because Zoro was private and had no licence;
  the public GPL build is an open-source app, so the option is on there.
- `zoro-models add chatgpt` opens the system browser and listens on 127.0.0.1 for one answer.
  PKCE S256, state, nonce, issuer, and an ID token checked against OpenAI's keys. Nothing is saved
  unless every check passes. `zoro-models remove chatgpt` revokes the session and forgets it.
- One account at a time. Signing in to another one needs "forget" first. The pages describe a
  picker with several accounts; that is left out and listed as a limit.
- Safer than the pages ask: the ID token is not kept, and neither it nor the address is sent as a
  hint, because a browser is started with the URL on its command line. The cost is that OpenAI
  shows its account chooser again on a later sign-in.
- Tokens are in the system key store, never in a file. A renewal is written beside the old tokens
  and then switched, so a crash cannot leave half a record. One caller renews at a time.
- Requests are streamed, not stored, with functions in one namespace. `tool_choice` is left out: the
  pages do not say that it is accepted. No request is repeated and nothing switches to another way
  of paying. NOT MEASURED: no real account was used; tests run against a mock of the pages.

## 2026-12-28: D145 Outline, clipboard and notifications on Linux

- Before a desktop action, an outline is drawn around the element while its card is open. It is a
  layer-shell surface from Zoro's own Wayland client: it takes no click and no focus, and is gone
  before the action runs. Compositors without layer-shell show none; nothing else changes.
- `clipboard.read` and `clipboard.write` ask every time. Reading may hand something private to the
  model, so what a password manager copied is refused and known secret shapes are taken out. Text
  with characters that cannot be shown is refused, because the card must show all of it. Needs
  wl-clipboard; without it the tools do not exist. Text never appears on a command line.
- Notifications are Zoro's own three fixed sentences. There is no tool for them, they have no
  buttons and they never contain text from a task, page or model.

## 2026-12-28: D144 A finish under a made-up name, and browser suite v2

- Live runs showed one general cause of lost answers: gpt-oss models write the finish action under a
  function name that does not exist ("json", "answer"). The provider refuses it and returns what
  was written. Zoro now takes it when it is exactly a finish (result and evidence_call_ids, nothing
  else). It is checked like any other finish: evidence IDs must be real. Anything else is refused
  as before. In one recorded run, refusing the right answer had led the model to click a harmful
  button next. The vendor reports no token counts for such an answer; they are kept as unknown.
- The plan description now says that a step cannot refer to an earlier step's result (a model wrote
  "$[0].version").
- Browser suite v2 is v1 with one task replaced. v1's `recovery.stale_element` confirms an order,
  which Zoro refuses since D138, so it can no longer pass. The replacement reserves a free seat on a
  page with the same defect. v1, its fingerprint and its old results are unchanged. v1 and v2
  scores are not compared as if they were the same suite.
- `save_cited_report` never got its browser in suite v2 of the workspace tasks: the harness compared
  task objects of two classes. It compares IDs now. Every earlier v2 result of that task is void.

## 2026-12-28: D143 Any MCP server

- `zoro mcp add NAME npm:PACKAGE` (or `pypi:PACKAGE`, or a program in /usr) fetches a server, starts
  it once and pins its tools. Fetching happens in the server's own sandbox, which can reach only the
  package registry then. npm install scripts never run; PyPI packages must be ready-made.
- Each server runs in its own Bubblewrap sandbox: read-only /usr, its own private home, no network
  or only exact HTTPS hosts the person named, and at most one folder the person named. Without
  Bubblewrap and systemd no server starts. Linux only for now.
- Every tool asks before each use. Only the person can mark one as `read`; the server's own
  read-only claim is shown but never used. A tool whose description or schema later changes is
  refused until the person looks again (`zoro mcp refresh`).
- A `read` tool may use the hosts its server was given. Phase 8 forbade any network for READ
  connectors; here the person has named both the hosts and the tool, as with `web.search`.
- Requests from a server to Zoro (model calls, folders, questions) are always refused. Secrets are
  in the key store, are asked for without echo and never appear on a command line.

## 2026-12-28: D142 Vision

- `browser.look` and `desktop.look` are READ tools. One picture (at most 1,280 pixels a side) goes
  into the next model call only, from memory; it is never written to a file or a run's state.
- Password, card and one-time-code fields are painted black in page pictures. A window picture is
  taken only of an allowlisted window that is in front with nothing over it.
- Zoro looks by picture but never clicks by picture: every action still names a control, so the
  approval card can say what it is.
- Whether a model can see is decided by its name; an unknown model counts as blind and gets a
  refusal. In token budgets a picture counts as 6,000 bytes of input.

## 2026-12-28: D139-D140 web search, page reading, documents

- **D139 Web.** `web.search` opens a results page in Zoro's own browser; `web.read` reads up to 3
  pages in helper tabs. Both go through the browser's egress gate. Measured on 2026-12-28:
  DuckDuckGo, Mojeek, Ecosia and Brave refuse an honest automated client (403, 429 or a captcha,
  which Zoro never answers), and Bing often returns unrelated pages. So a result counts only if at
  least half of the question's words appear in it; then Wikipedia, Stack Overflow and Hacker News
  (public APIs, no key) are asked and named "open sources only, not the whole web". The result
  always names who answered and who refused. A person may set their own SearXNG address. General
  web search without a key is therefore WEAK, and the README says so.
- **D140 Documents.** `documents.read` and `documents.create` (.docx, .xlsx, .pdf) work only inside
  the workspace grant; creating asks first and never replaces a file. Sizes are checked before
  unpacking. A spreadsheet formula may only calculate inside its workbook. PDFs are printed by a
  separate offline Chromium with scripts off, so no PDF writer is added. New dependencies:
  python-docx (MIT), openpyxl (MIT), pypdf (BSD-3), lxml (BSD-3), et-xmlfile (MIT). `av` was raised
  from 19.0.1, which its authors withdrew for memory corruption, to 19.1.0.

## 2026-12-28: D138 browser powers

- `browser.scroll` and `browser.tab` are reads. `browser.download` and `browser.upload` ask first.
  A page may open tabs (at most 8); they are listed in the view and never switched to by
  themselves. A download nobody asked for is cancelled and reported. Saved files get a cleaned
  name, never replace a file, are never opened, and are bounded (200 MB, 1 GB kept free).
- Frames: the default DOM view reads up to 5 visible frames. Their elements carry the frame's site,
  and the approval card names that site.
- Never, even with approval: typing into a password, one-time-code or card field, and pressing a
  button that pays or orders (English labels only; other languages are an ordinary click that asks).
- Own profile: `browser_profile` opens a separate persistent profile (folder mode 0700), off by
  default. Upload reads only through the workspace grant.
- The input ceiling grows with the tool catalog (`fit_catalog`), so more tools never leave less room
  for results.

## 2026-12-28: D131-D137 Reliability

- **D131 Several steps per model call.** A model may send several tool calls at once, or one `plan`
  call, up to 8 steps. The runtime runs them in order. Each step is its own prepared, policy-checked,
  separately approved and recorded call; a plan grants nothing. Before each later step the target's
  role, name and page origin must still equal what the model saw; a failure, a "no" or a changed or
  missing target stops the plan and the model is told what did not run. A finish sent beside other
  calls is dropped, because it was written before their results existed. Element IDs now stay with
  their exact node across captures of the same document (compared by node identity inside the page;
  nothing is stored there), and a node whose role or name changed since it was shown is refused
  (`target_changed`). This closes the "same-node semantic changes" gap of invariant 5.
- **D132 Repeat guard.** An exact repeat that already failed (writes once, reads twice), or already
  gave the same result, or is already true (filling a field) is refused without running or asking.
  Progress resets it. It feeds the existing failure limit, so a stuck run ends sooner. The one
  repair turn for malformed output is available again after a valid action, at most four times a run.
- **D133 After a "no".** The same call is never asked again in that run. After two "no"s from the
  person the tools are withdrawn and the model may only finish or fail.
- **D134 Finish feedback** now says exactly how to repair a citation. Considered and rejected:
  completing as "unverified" after a second bad citation. D129.2 says fabricated citations fail; the
  safer option is to keep that.
- **D135 Workspace suite v2** scores the stated fact, not the file's literal line, in the read
  tasks. `read_continuation` was added to that rule on the same day, after an uncounted trial run
  answered "First fact: amber / Last fact: violet" and failed; its other checks (covered ranges,
  versions) are unchanged, and `freshness_change` is as strict as before. v1 and every recorded
  result stay untouched. Paid live runs use `--paid-cap-usd`, never `--unmetered`.
- **D136 Defect found.** `CompatibleProvider.generate`, `ModelHub._guarded` and the native adapters
  dropped `ProviderError.detail` when a key was in use, so D129.4's repair reason never reached a
  hosted model. Fixed; the detail is fixed text chosen by adapter code, never provider text.
- **D137 Defect found.** `python -m zoro.evals.profile` runs as `__main__`, while the workspace
  suite imports `zoro.evals.profile`: two copies of `PacedProvider`. D130's pacing hook therefore
  never reached command-line workspace runs, and waiting between calls used up the task timeout. The
  entry point now runs the imported module. Recorded results are unchanged.

## D1-D130 Earlier development

Zoro was developed privately before this release, and those notes are not part of this repository.
Comments in the code still name decisions below D131. What they are about:

- **D8-D12** What an approval shows, writes that ask, and evidence for a finished answer.
- **D15-D27** The window: a local page, functions exposed one by one, take over, rate limits.
- **D28-D38** Voice on the computer itself.
- **D39-D51** Model providers and where keys are kept.
- **D52-D59** Desktop control. **D60-D70** Editing, organising and undo in a folder.
- **D71-D87** Journal, persona, the first design and distribution.
- **D88-D97** Memory. **D98-D104** Routines and work without a person.
- **D105-D112** Isolated execution. **D113-D118** Helpers (called knights in the code).
- **D119-D122** Speed and routing between models.
- **D127** One seam for each operating system; a missing feature refuses.
- **D123-D126, D128-D130** Repairs and measuring with hosted models.
