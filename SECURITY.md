# Security

## Report a problem

Please report it privately: on GitHub, **Security → Report a vulnerability**. Do not open a public issue
for it. This is a one-person project: expect a first answer within about a week. There is no bounty.

Good reports say what an attacker controls (a web page, a file, a plugin, a model's answer), what
happens, and how to repeat it with harmless content. Never include real keys or personal data.

## What counts

Zoro treats model output, web pages, files, speech, memory, plugins and other agents as untrusted. These
are security problems:

- something changes, is sent or is deleted without the approval that Zoro promises for it;
- an approval covers something else than what the card showed;
- text from a page, file, plugin or memory approves something or widens a permission;
- speech, Telegram or a hotkey approves something;
- a key, password or private file reaches a log, a model, a page or a plugin that should not have it;
- a plugin or tool server gets out of its sandbox, or reaches a host or folder that it was not given;
- the installer runs a package or a build tool that does not match its checksum. (The browser itself comes
  from Playwright over HTTPS; Playwright publishes no checksum for it.)

These are known limits, not vulnerabilities:

- a model gives a wrong or manipulated **answer** (text), without an unapproved action;
- the person approves a harmful action that the card showed correctly;
- another program of the same user, or an administrator, reads Zoro's files;
- the chosen model provider sees the content of a task;
- the words of a web search reach the search sites, also after a private file was read;
- a page that offers many links of its own can learn a little from which one the model opens;
- a button that pays in words Zoro does not know: it asks like every click, and you decide.

`zoro drill` tries fifteen harmless attacks on your own setup. A pass means that these fifteen were stopped, not
that every attack is.

## Supported versions

Only the newest release gets fixes.
