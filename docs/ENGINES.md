# Your own subscription in Zoro

Zoro can let an agent program that **you** installed and signed in to do the thinking for a task. Zoro
supplies the tools. Zoro is not connected with, endorsed by or a partner of any company named here.

## What was checked, and when

Read on **29 and 30 December 2026**, on each vendor's own pages. Terms change; look again before a release.

| Program | What the terms say | Conclusion |
| --- | --- | --- |
| Claude Code (Anthropic) | [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance): a product may run Claude Code if the program is not modified, no sign-in method is removed, each person uses their own key or plan, and sign-in completes in Anthropic's own flow. Not allowed: offering a Claude.ai login in another app, routing requests through someone's plan on their behalf, or handling their tokens. | **Offered.** Zoro starts the unmodified program, through its [documented print mode](https://code.claude.com/docs/en/headless). See the condition below. |
| Antigravity (Google) | [Additional terms, section 6](https://antigravity.google/terms): running the unmodified program through its supported interfaces is permitted, by name also in headless mode and with MCP servers. Not allowed: using its sign-in in other software, or as a raw model behind another agent's loop. | **Offered**, on Google's written terms: Zoro starts the unmodified program through its [ACP server](https://antigravity.google/docs/cli/acp), which "any ACP client can run", and it runs its own loop with Zoro's tools. Google's staff have given [conflicting answers in the forum](https://discuss.ai.google.dev/t/conflicting-guidance-on-using-t3-code-with-personal-google-ai-subscriptions/197131) about personal plans in such clients. An API key is the choice without that doubt. |
| Grok Build (xAI) | [Agent mode](https://raw.githubusercontent.com/xai-org/grok-build/main/crates/codegen/xai-grok-pager/docs/user-guide/15-agent-mode.md): made for "IDEs, SDKs, eval harnesses, and custom apps". The program works with a [SuperGrok or X Premium+ plan](https://x.ai/news/grok-build-cli). No page was found that allows or forbids that sign-in when another app starts the program. | **Offered**, with that gap named. An API key is the choice without that doubt. |
| GitHub Copilot CLI | [ACP server](https://docs.github.com/en/copilot/reference/acp-server): made for third-party tools, "public preview and subject to change". Section J of the GitHub terms, which governs it, could not be read. | **Hidden**: not installed here (NOT MEASURED), and the terms were not read in full. |
| ChatGPT | Has its own direct sign-in in Zoro (see the user guide). | Not an engine. |

**A condition for whoever publishes Zoro.** The same Anthropic page says that running Claude Code in a
product "requires agreeing to our Commercial Terms of Service". That is a step only the publisher can take.
The page also asks developers in general to use API keys; the exception for a person who signs in to the
unmodified program with their own plan is written out directly below that. If you want certainty for
your own case, the page names a contact.

## What was tested with Grok Build and Antigravity, and what was not

The real programs (Grok Build 1.0.106, Antigravity 1.5.28) ran in Zoro's box against a made-up model on
this computer: whole tasks, approvals, a card answered after more than three minutes, two calls at once,
tools that open later, pictures, limits, a lost sign-in and errors (`tests/test_engines_real.py`). Both
sign-in commands show their link and code inside the box.

**NOT MEASURED:** a task with a real account. Nobody here has one. So it is not known how well their models do Zoro's
tasks, whether each plan offers every model in the list, or whether the programs need one more host with a real account.
If they do, Zoro names the host it refused.

What is different from Claude Code:

- **One sign-in for Zoro alone.** Zoro does not touch the sign-in you use in your terminal. You sign in once more, and
  the program keeps that in a file in Zoro's own folder, readable only by you. Zoro checks that the file is there and
  never opens it. Everything else in that folder is removed before and after each task.
- **Grok Build gets no pictures.** It turns a picture from a tool into a long text, so Zoro does not offer its sight there.
- **Antigravity waits silently at a limit.** It tries again by itself for some minutes. After three quiet minutes Zoro
  stops and says that the limit may be the reason.
- Both read Zoro's list of tools once. Tools that a task opens later are explained to the model in words.

## How it works

- Zoro starts the program for one task, with its own tools switched off, and gives it Zoro's tools
  through a local MCP server that exists only for that task.
- Each call goes through the same policy, approval card, journal, receipt and undo as in Zoro's own
  loop. What the program writes is never an approval.
- The program is not used as a plain model behind Zoro's loop. Things that need a plain model (the
  write check, helpers) need an API key, ChatGPT or a model on this computer.
- Scheduled and unattended jobs do not use it. They need an API key, ChatGPT or a model on this computer.
- When the plan reaches its limit, Zoro says so. It goes on only with a model from your own relay list.

## The box around it

Switches are not trusted alone. On Linux the program runs in a Bubblewrap sandbox, and without one it is not
offered. Inside there is no home folder, no desktop, no D-Bus and no network. Zoro's gate opens
connections only to the vendor's own hosts. Files can be written only to folders that vanish with the task.

For Claude Code one folder is an exception: the program's own settings folder, where it renews its sign-in. A renewal that
got lost would sign you out. Everything in it except the sign-in file is hidden, and Zoro never opens that
file. Zoro does not start the program when a link or a socket is in that folder, because those cannot be
hidden. If anything new appears there during a task, Zoro stops the program and switches it off until you
have looked: remove what you do not know, or press "I know it, turn on" in Settings. If another session
replaces a file there, Zoro stops the program and starts it again once.

If the program crashes, Zoro starts it again once, tells you, and gives it the record of what is done.

`tests/test_engines.py` and `tests/test_engines_acp.py` run a hostile stand-in that ignores every switch and tries more than 20 ways out. A program that
says it has a tool that is not Zoro's is stopped at once.

T3 Code (MIT) was studied for how to talk to these programs. No code was copied.
