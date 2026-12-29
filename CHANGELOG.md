# Changes

The format follows [Keep a Changelog](https://keepachangelog.com), and versions follow
[Semantic Versioning](https://semver.org).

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
