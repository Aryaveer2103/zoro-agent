# Zoro's design

One idea carries everything: **Zoro is the pointer, alive**. The same small red character stands in the window, on the desktop, in the logo and in the film. It shows
what is really happening, and it asks when it needs you. Everything around it is calm, so that the next thing to do is always plain.

The colours are made by `src/zoro/shell/palette.py` (`scripts/make_palettes.py` writes `palettes.css`); shapes and sizes live in `src/zoro/shell/ui/app.css`.

## Rules

1. **One thing to do.** The start screen has a greeting, one message box and three suggestions. Details open when they are wanted.
2. **The accent means one thing.** It appears where Zoro is, where it needs you, and on the one main button.
3. **Both answers look the same.** "Not now" and "Go ahead" have the same size, weight and colour. "Not now" comes first and has the focus. Enter alone decides nothing.
4. **Say what is true.** Text that is still being written says that it is not checked yet. A receipt shows the proof, what was not done and what cannot be undone.
5. **Plain words.** Short sentences, no jargon where a normal word exists. Exact facts (paths, tools, addresses) are in the monospace font.
6. **Small text is still text.** Nothing below 13 px except the labels under the place icons (12 px), and secondary text reaches 4.5:1 as well.
7. **Everything works from the keyboard**, and the focus ring is always visible.
8. **At rest nothing moves** except a blink now and then in the window in front. Backgrounds move only when a person chose one, only in front, and never when the system asks for less motion.

## The character

`ui/mark.js` draws it in the window, `shell/pet.py` on the desktop, from the same outline. Its state always comes from the real state.

| State | What it does |
| --- | --- |
| idle | stands and blinks |
| listening | a ring follows the voice |
| thinking | sways and looks up |
| working | hops |
| waiting for you | jumps once in a while |
| speaking | moves with the sound that is played |
| done | smiles |
| stopped with a problem | leans to one side |

The logo is a round Z with the character in its gap (`installer/icon.svg`; `installer/make_icon.py` writes the other files).

## Colour

Ten schemes, each light and dark: Zoro, Ember, Ocean, Forest, Plum, Rose, Sand, Slate, Midnight, Carbon; also "My own" and the colours of the desktop. A scheme is a hue and a tone in OKLCH. Lightness is
fixed per role, so text reaches 4.5:1 and controls 3:1 in every one (`tests/test_contrast.py`).

## Type

- **Hanken Grotesk** (variable, OFL): everything that is read.
- **Newsreader** (OFL): the greeting and page titles, nothing else.
- **Geist Mono** (OFL): exact facts, code, keys.

They are bundled as subsets. Nothing is loaded from the internet. A person can choose Geist or Figtree instead, or a larger size.

## Layout

| Width | What you see |
| --- | --- |
| 980 px and more | places on the left, the conversation, and on the right, when wanted, what Zoro is doing |
| 640 px and less | the places move to the bottom |
| 260 px high and less | the quick bar: only the message box. It grows by itself when Zoro has a question |

Corners are round: pills for buttons, 14 to 26 px for surfaces. Borders are rare; a surface is told apart by its tone. Shadows only on what floats.

## Checking a change

`python tests/capture_ui.py <folder>` takes a picture of every screen in both themes and three sizes and fails loudly when something is wider than the window. `tests/test_window_real.py` and
`tests/test_pet_linux.py` open the real window and the real companion in a private desktop.
