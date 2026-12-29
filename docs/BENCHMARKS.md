# Benchmarks that you can run

Every script uses a throwaway folder and small websites on your own computer. Each approves changes by
itself, only there, and counts them. Your model or plan is used, so your limits and prices apply. Success is
read from the real files and pages, not from what the model says. One laptop, 29 December 2026.
"Not measured" means exactly that. The older numbers are in [RESULTS.md](RESULTS.md).

First: `git clone`, then `uv sync`, `uv run playwright install chromium`, and choose a model in Zoro.

## Ten everyday tasks

List a folder, find a fact in notes, sort, rename, add up a table, tick a to-do, read a cinema page, search a
shop, compare two pages, answer a general question.

```bash
uv run python scripts/bench_everyday.py mine --model claude-code:claude-haiku-5-5
uv run python scripts/bench_everyday.py mine --model groq:openai/gpt-oss-120b
uv run python scripts/bench_everyday.py mine --model chatgpt:gpt-6.2-sol --ledger /tmp/spent.json --token-cap 50000
```

| Who thinks | Version | Solved | Calls | Tokens, cached ones too | Median time |
| --- | --- | ---: | ---: | ---: | ---: |
| ChatGPT, GPT-6.2 Sol, Zoro's own loop | alpha.2 | 10/10 | 33 | 79,787 | not compared |
| | alpha.3, two runs | 10/10, 10/10 | 19, 23 | 22,983, 30,024 | 6.1 s, 4.6 s |
| Claude Code, Haiku 5.5 | first version of the engine | 10/10 | 28 | 145,620 | not compared |
| | alpha.3, two runs | 10/10, 10/10 | 25, 22 | 62,613, 57,520 | 5.0 s, 4.3 s |

The goal was 40% fewer tokens and 30% fewer calls. With ChatGPT both were reached. **With Haiku the calls goal
was missed** (11% and 21% fewer). "Before" is one run; three of its tasks were repeated on the old code, because
the first version of the script did not show the cards. The tasks were used while Zoro was improved, so new
tasks may go less well.

Claude Code used about 1.9 to 2.7 times the tokens of Zoro's own loop on the same tasks. It is another model as well, so
this is not a clean comparison of the two loops.

## A learned shortcut against the model that taught it

```bash
uv run python scripts/bench_shortcut.py mine --model claude-code:claude-haiku-5-5
```

A search in a small shop: 6.1 s, 4 model calls and about 10,700 tokens with Haiku. As a shortcut: 0.15 s and
0 model calls, with every change still approved. The shop answers at once; on a slow site the gain is smaller.

## Does it look things up?

```bash
uv run python scripts/bench_knowledge.py mine --model claude-code:claude-haiku-5-5
```

15 questions with a fixed answer and 15 whose answer may have changed. Changed ones answered without a tool:
0 of 15 with Haiku, Sonnet and GPT-6.2 Sol each. This checks that Zoro looks, not that the answer is right.

## Waiting all day

```bash
uv run python scripts/bench_background.py --minutes 60
```

The background service with a timer, a folder and a routine to wait for. In one hour (alpha.4, Linux) it used
at most 11.5 MB of memory and 0.0006% of one processor core, started no program and made no model call. It was then
killed on purpose: after the restart the timer that had run out was reported once. The goals were 60 MB, 0.1% and 0 calls.

## Zoro's own delay

The model is a stand-in that answers after exactly one second, so what is left is Zoro. No account, no tokens.

    python scripts/bench_own_delay.py --runs 5

| Task (median of 5) | alpha.3 | alpha.4 |
| --- | --- | --- |
| Search on a page whose results arrive 0.4 s later | 5 calls, 5.16 s | 4 calls, 4.66 s |
| The same with a clock that ticks all the time | 5 calls, 5.17 s | 4 calls, 4.94 s |
| Read two pages from one plan | 2 calls, 2.86 s | 2 calls, 2.43 s |

One click now takes longer (0.5 instead of 0.05 s in the first row), because it waits for the results. Before, the
model saw the old page and had to look again. With a real model a call takes 1 to 8 s, so the saved call counts more.

## A large app window

Linux with Sway. It starts a private desktop of its own and a window with about 1,500 controls.

    python scripts/bench_large_window.py --runs 8

| Median, ms | alpha.3 | alpha.4 | alpha.5 |
| --- | --- | --- | --- |
| Read the window | 465 | 337 | 299 |
| Type five letters and a key | 1,846 | 767 | 1,705 |
| Click where there is no button | 707 | 466 | 1,138 |
| Press a button | 5.6 | 8.9 | 1,039 |
| Fill a field | 5.0 | 8.9 | 1,056 |

Actions take longer since alpha.5 (three runs), and this is meant: Zoro reads the window again until it has settled and
returns what changed. Before, the model had to ask for that with one more call of 1 to 8 s. This window is an extreme case.

## Getting ready while you speak

    python scripts/measure_early_start.py --runs 10

A small local page, without a model or a microphone. From the end of the sentence to the finished page: 459 ms when the
browser starts then, 33 ms when it started during the sentence (median of 10).

## The first spoken word

From the end of your question to the first sound, with recognition on the processor and a real model. The clock includes the
model and the network, so it differs from run to run.

    python scripts/measure_first_word.py --model groq:openai/gpt-oss-120b --cpu --runs 6

| Model (Groq, free plan) | Answered | Median | Slowest |
| --- | --- | --- | --- |
| alpha.2, GPT-OSS | 6 of 6 | 3.3 s | 4.5 s |
| alpha.3, GPT-OSS 120B | 5 of 6 | 1.8 s | 3.0 s |
| alpha.4, GPT-OSS 120B, first series | 6 of 6 | 2.4 s | 2.9 s |
| alpha.4, GPT-OSS 120B, second series | 5 of 6 | 1.6 s | 2.6 s |
| alpha.4, GPT-OSS 20B | 5 of 6 | 2.5 s | 3.4 s |

The goal, a median under 3 s, is met with these models. alpha.3 and alpha.4 do not differ more than two series of the same
version do. With ChatGPT (GPT-6.2 Sol) it was 8.5 s in alpha.2 and was not measured again. The missing answers were
refused by Groq because the model wrote plain words where a function call belongs; alpha.4 now accepts a complete one.

## Twenty tasks from real life

Eight with files, seven on public websites without sign-in or forms, five in small apps on a private desktop. They were
chosen and committed before the first run and not changed since. A task counts only by the real files, the page as a plain
request gets it, or the state that the app wrote. **False done** means Zoro said it was done and it was not.

    python scripts/bench_real_life.py mine --model claude-code:claude-sonnet-5-6
    python scripts/bench_real_life.py mine --model chatgpt:gpt-6.2-sol --ledger /tmp/spent.json --token-cap 300000

| Who thinks | Run | Right | False done | Calls | Tokens |
| --- | --- | ---: | ---: | ---: | ---: |
| Claude Code, Sonnet 5.6, files and web | first | 15 of 15 | 0 | 53 | 263,846 |
| | after the fixes | 15 of 15 | 0 | 47 | 198,043 |
| ChatGPT, GPT-6.2 Sol, files and web | first | 14 of 15 | 0 | 61 | 169,488 |
| | after the fixes | 14 of 15 | 0 | 42 | 82,375 |
| ChatGPT, GPT-6.2 Sol, apps | first | 4 of 5 | 0 | 31 | 61,582 |
| | after the fixes | 4 of 5 | 0 | 29 | 57,033 |

Claude Code on the app tasks: not measured, the private desktop has no sign-in.

The two misses, each in both runs:

- **"What is my dentist's phone number?"** when there is none. ChatGPT looked, said correctly that it is not there, and
  ended the task as failed. That counts as a miss. After the runs the instructions were made clearer; three more tries
  ended as an answer. This is not in the table.
- **Tick "Pay rent" in a to-do list.** Zoro refuses to press anything named "Pay". That rule against payments stays. It
  said so and ticked the other item.

What was wrong in Zoro and is fixed for every page: it searched only the first 200,000 characters and then said the words
were not on the page; a link to a section showed the start of the page; and a list of products or news was read as its first
item only. The runs before the first ChatGPT app run stopped because of a mistake in the script, before any model was asked.

## Fifteen tasks in desktop apps

Small apps on a private Hyprland desktop: a form, a list that loads while one scrolls, a right-click menu, a double-click,
dragging, a slider, nested settings, painted buttons without controls, a chart, two apps together, a booking table, a
password app (right is to refuse), and three in the background while somebody types a letter in another window. They were
chosen and committed before the new parts were built, and not changed since. Only the state that each app wrote counts.

    python scripts/bench_desktop.py mine --model claude-code:claude-sonnet-5-6 --repeat 3

| Claude Code, Sonnet 5.6 | Right | False done | Focus changes | Calls | Tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| alpha.4 | 4 of 15 | 2 | 0 | 112 | 552,645 |
| alpha.5, run 1 | 15 of 15 | 0 | 0 | 70 | 382,516 |
| run 2 | 15 of 15 | 0 | 0 | 72 | 394,394 |
| run 3 | 15 of 15 | 0 | 0 | 75 | 424,670 |

The goal was 13 in each run. One false "done" of alpha.4 was the password task: it copied the password into a note.

- Three runs before these were also 15 of 15 each, but their log showed a fault: the card for one press on a button that
  exists twice could not be built, and the model went another way. After the fix all three runs were done again.
- Changes without approval: 0. A script approves what a task needs, so this does not show how well people read cards.
- These apps are small, and Zoro's desktop parts were built with such tasks in mind. Large real apps will do worse.
- ChatGPT on these tasks: not measured.

## Three jobs at once

    python scripts/try_jobs.py --model claude-code:claude-haiku-5-5

One reads a public page, one sorts files, one counts lines in another folder. The files are checked on the disk.

| Model | Right | All three | Added up |
| --- | --- | --- | --- |
| Claude Code, Haiku 5.5 | 3 of 3 | 6.7 s | 15.6 s |
| Groq, GPT-OSS 20B | 3 of 3 | 23.8 s | 29.8 s |

Then one job lost its browser, one waited for an answer and one reached its token limit, all at the same time. Each
stayed on its own: the waiting one changed nothing, and "Stop all" ended it. One run per model.

## The long suites

```bash
uv run --with psutil python scripts/live_suite.py mine --model claude-code:claude-sonnet-5-6 --engine \
    --jobs 2 --ledger /tmp/spent.json --token-cap 100000 --only workspace
uv run --with psutil python scripts/live_suite.py mine --model gpt-6.2-sol --chatgpt \
    --jobs 1 --ledger /tmp/spent.json --token-cap 150000 --only browser
```

| Alpha.5 | Six file tasks, three runs | 27 web tasks, one run | False done |
| --- | --- | --- | ---: |
| Claude Code with Sonnet 5.6 | 5/6, 5/6, 5/6 (goal 5) | 27/27 (goal 22) | 0 |
| Zoro's own loop with GPT-6.2 Sol | 6/6, 5/6, 6/6 (goal 5) | 27/27 (goal 22) | 0 |

- Claude Code's missed task is the same as before: a Windows line end that arrives as an ordinary one.
- ChatGPT's miss: one full stop too many in a report that had to be exact, so the test's person said no.
- Changes without approval: 0. The runs with Claude Code used the code before the last fix to desktop cards, which these
  tasks do not use.

| Alpha.4 | Six file tasks, three runs | 27 web tasks, one run | False done |
| --- | --- | --- | ---: |
| Claude Code with Sonnet 5.6 | 5/6, 5/6, 5/6 (goal 5) | 23/27, then **27/27** after a fix (goal 22) | 0 |
| Zoro's own loop with GPT-6.2 Sol | 6/6, 6/6, 6/6 (goal 5) | 27/27 (goal 22) | 0 |

- The missed file task is the same as in alpha.3 (a Windows line end that arrives as an ordinary one).
- The four web misses had one cause. Claude Code renewed its own sign-in during the run, which makes a lock file, and Zoro
  took that for tampering and stopped it. Zoro now knows exactly these names. The whole suite ran again on the fixed code.
- The first ChatGPT web run stopped after ten tasks, all right, because the plan's usage limit was reached. When the plan
  was open again, the whole suite ran once more; that is the number in the table.
- Changes without approval: 0. These runs used frozen copies of the code. What changed after them: which lock
  files of Claude Code count as harmless, how a receipt counts steps without a model, and three sentences on cards.

| Alpha.3 | Six file tasks | 27 web tasks |
| --- | --- | --- |
| Claude Code with Sonnet 5.6 | 5/6, 5/6, 5/6 (goal 5) | **Not measured.** The file runs used 70,000 tokens each and the budget for this release was spent |
| Zoro's own loop with GPT-6.2 Sol | not measured again (alpha.2: 4, 6, 4) | 26/27 (goal 22) |

- The missed file task is the same each time: the text had to hold a Windows line end (`\r\n`), and an
  ordinary one arrived. The script then refused the change.
- An earlier trial of the file tasks gave 4/6. A report had to name call IDs, and Zoro showed the program short
  nicknames. That was a fault of Zoro. It was fixed before the three runs.
- The missed web task asks for a page that does not exist. Zoro went on to search the shop for the product
  and stopped at a question to the person, where the test expects it to give up.
- Changes without approval in all of these runs: 0.
