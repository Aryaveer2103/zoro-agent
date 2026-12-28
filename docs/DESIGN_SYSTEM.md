# Zoro's design

One idea carries the whole window: **the line**. A task is one line down the conversation, with a
tick for every step. When Zoro needs you, the line stops and the question stands in the gap. The
mark says the same thing: a Z drawn in one stroke, with a gap in the middle. It crosses the gap only
when it may.

The tokens live in `src/zoro/shell/ui/app.css`. This page says what they are for.

## Rules

1. **Colour means one thing.** The window is black, white and grey. The signal colour appears only
   where Zoro is moving or needs you. If nothing is yellow, there is nothing to do.
2. **One loud thing at a time.** A question is a solid block of the signal colour. It takes the place
   of the message box, so there is never something else to click.
3. **Both answers look the same.** "Not now" and "Go ahead" have the same size, weight and colour.
   "Not now" comes first and has the focus. Enter alone decides nothing.
4. **Say what is true.** Text that is still being written says that it is not checked yet. A receipt
   shows the proof, what was not done and what cannot be undone.
5. **Plain words.** Short sentences, no jargon where a normal word exists. Exact facts (paths, tools,
   addresses) are in the monospace font, so they are easy to tell from Zoro's own words.
6. **Everything works from the keyboard**, and the focus ring is always visible.
7. **Nothing moves at rest.** No timer runs while Zoro is idle, hidden, or when the system asks for
   less motion.

## The mark

`mark.js` draws it. The state is always the real state from the view, never decoration.

| State | What it looks like |
| --- | --- |
| idle | the Z with its gap |
| thinking | a dot blinks in the gap |
| working | a stroke travels along the Z |
| waiting for you | the halves pull apart, the dot grows |
| listening | the dot follows the microphone level |
| speaking | the dot follows the sound that is played |
| done | the gap closes for a moment |
| stopped with a problem | the lower half slips and turns red |
| you are in control | thin outline |
| muted, asleep | half faded |

It ticks at most about once a second. An endless CSS animation cost 12 to 21 percent of a processor
core in an earlier window. The mark is original and is not based on any character.

## Colour

Dark is the base; light follows the system or the setting. Every text pair is at least 4.5:1 and every
control at least 3:1, for each theme and each of the five signal colours (`tests/test_contrast.py`).
The default signal colour is yellow, `#ffd400`.

## Type

- **Archivo** (variable, OFL): wide and heavy for headings, normal for text.
- **JetBrains Mono** (OFL): exact facts, code, keys.

Both are bundled as subsets. Nothing is loaded from the internet.

## Layout

| Width | What you see |
| --- | --- |
| 980 px and more | places on the left, the conversation, and on the right what Zoro is doing |
| less | the right side opens with "Details" (Ctrl+D) |
| 640 px and less | the places move to the bottom |
| 260 px high and less | the quick bar: only the message box. It grows by itself when Zoro has a question |

Radii are 4, 6 and 8 px. No shadows except on things that float above others.

## Checking a change

`python tests/capture_ui.py <folder>` takes a picture of every screen in both themes and three sizes
and fails loudly when something is wider than the window. `tests/test_window_real.py` opens the real
Linux window in a private desktop.
