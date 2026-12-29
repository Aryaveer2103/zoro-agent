# Zoro and three other projects

Read from each project's own documentation on 28 December 2026. "Not found" means that it was not
found there, not that it cannot exist. All three are older, larger and do more than Zoro.

| | Zoro | [Hermes Agent][h] | [OpenClaw][o] | [goose][g] |
| --- | --- | --- | --- | --- |
| Before it changes files, by default | Shows the exact plan and asks | [Asks for risky commands; a second model allows low-risk ones][h1] | [No session mode until you choose one; "Ask me" exists][o1] | [Does not ask; asking is a setting][g1] |
| Undo of file changes | Always kept for its own file tools | [Snapshots, off until you turn them on][h2] | [No; its rewind is for the chat only][o2] | Not found |
| Commands in a terminal | Only in a sandbox: when you rehearse a task on a copy, or when you set one up | Yes | Yes | Yes |
| Desktop apps | Linux: Hyprland and Sway, only apps on your list | [macOS, Windows, Linux][h3] | Through companion apps | [Yes, as an extension][g2] |
| Voice | Local speech, wake phrase | [Local speech, wake phrase][h4] | Yes, in companion apps | [Dictation][g3] |
| Chat apps | Telegram | Telegram, Discord, Slack, WhatsApp, Signal | Many | [Telegram, experimental][g4] |
| Systems | Linux; Windows experimental | macOS, Linux, Windows | macOS, Linux, Windows | macOS, Linux, Windows |
| Licence | GPL-3.0-or-later | MIT | MIT | Apache-2.0 |

**Choose another one** if you want a coding agent, many chat apps, macOS, or something with years of
users behind it. **Choose Zoro** if you want to see and undo each change on a Linux desktop.

[h]: https://github.com/NousResearch/hermes-agent
[h1]: https://hermesagent.com/docs/user-guide/security
[h2]: https://hermesagent.com/docs/user-guide/checkpoints-and-rollback
[h3]: https://hermesagent.com/docs/user-guide/features/computer-use
[h4]: https://hermesagent.com/docs/user-guide/features/voice-mode
[o]: https://github.com/openclaw/openclaw
[o1]: https://docs.openclaw.ai/gateway/permission-modes
[o2]: https://docs.openclaw.ai/web/control-ui/chat
[g]: https://github.com/aaif-goose/goose
[g1]: https://goose-docs.ai/docs/guides/managing-tools/goose-permissions
[g2]: https://goose-docs.ai/docs/mcp/computer-controller-mcp
[g3]: https://goose-docs.ai/docs/guides/sessions/in-session-actions
[g4]: https://goose-docs.ai/docs/experimental/remote-access/telegram-gateway
