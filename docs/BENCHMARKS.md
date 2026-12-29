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

## The long suites

```bash
uv run --with psutil python scripts/live_suite.py mine --model claude-code:claude-sonnet-5-6 --engine \
    --jobs 2 --ledger /tmp/spent.json --token-cap 100000 --only workspace
uv run --with psutil python scripts/live_suite.py mine --model gpt-6.2-sol --chatgpt \
    --jobs 1 --ledger /tmp/spent.json --token-cap 150000 --only browser
```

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
