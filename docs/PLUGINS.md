# Plugins and skills

A plugin adds skills, one small program, or both. It is a plain folder:

```
word_count/
  zoro-plugin.json
  skills/read_headlines.json
  server.py
```

A complete example is in [examples/plugins/word_count](../examples/plugins/word_count).

```
zoro plugin check FOLDER                 show what it is; nothing is installed
zoro plugin add FOLDER [--folder PATH]   show it, ask you, install it
zoro plugin list
zoro plugin remove ID                    remove it, its files and its secrets
```

## zoro-plugin.json

| Field | Meaning |
| --- | --- |
| `format` | Always `1` |
| `id` | Small letters, digits and `_`, at most 16 characters |
| `name`, `version`, `description`, `author`, `license` | Shown before installing. `version` is like `1.2.0` |
| `skills` | Skill files inside the folder, at most 20 |
| `program.command` | `["python3", "server.py"]` or `["node", "server.js"]`, then arguments |
| `program.hosts` | HTTPS host names the program may reach. Leave it out for no internet |
| `program.secrets` | Names like `API_TOKEN`. Zoro asks for the values and keeps them in the key store |
| `program.folder` | `none`, `read` or `write`: one folder the person chooses, seen as `/files` |

Unknown fields are refused. A plugin has at most 400 files and 20 MB, and no links.

## What a program can do

The program is an [MCP](https://modelcontextprotocol.io) server on standard input and output. It
runs in its own sandbox: it sees `/usr` (read only), its own private home and the chosen folder.
It cannot see your files, your other programs, your keys or your local network. It gets 1 GB of
memory. It needs Linux with Bubblewrap and systemd; on other systems it does not start.

Its tools ask the person before every use. Only the person can change that, for one tool at a time,
with `zoro mcp risk ID TOOL read`. What the program says about itself decides nothing. Libraries
must be inside the folder; nothing is downloaded when a plugin is installed.

## Skill files

A skill is a list of steps. It is data: it cannot hold code, permissions or text to be typed.

```json
{
  "format": 1,
  "name": "Read a page's text",
  "description": "Opens one page and reads its text.",
  "plan": {
    "params": [{"name": "page", "description": "The address of the page"}],
    "steps": [
      {"tool": "browser.navigate", "args": {"url": "{page}"}},
      {"tool": "browser.extract_text"}
    ]
  }
}
```

- Tools: `browser.navigate`, `browser.get_page_state`, `browser.wait_for`, `browser.extract_text`,
  `browser.click`, `browser.type`, `browser.select`, `workspace.read`, `workspace.list`.
- `browser.click`, `browser.type` and `browser.select` need a `target`: the role and the visible
  name, for example `{"role": "button", "name": "Search"}`. It is found again on the live page.
- `browser.type` takes only a parameter (`{"text": "{query}"}`), so the person gives the text.
- A click, a typed text or a choice asks first when the skill runs, as always.
- Text that tries to give Zoro orders is refused.
