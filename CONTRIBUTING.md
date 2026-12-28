# Contributing

Thank you. Small, clear changes are easiest to accept.

- **A bug:** open an issue with the steps. Remove private text from logs first.
- **A bigger idea:** open an issue before you write code.
- **A new ability:** think of a [plugin](docs/PLUGINS.md) first. It needs no change here and runs in a
  sandbox.
- **Reports from Windows, GNOME and KDE** help most right now.

## A change

1. Set up as in the [developer guide](docs/DEVELOPER.md) and read "Rules that hold everywhere" there. A
   change that weakens one of them is not accepted.
2. Write a test that fails without your change.
3. Run the offline tests, ruff and mypy.
4. Say in the pull request what you tried by hand and on which system.

New dependencies need a good reason and a licence that fits the GPL. Run `scripts/licences.py` and
`scripts/export_uv_constraints.py` after changing them.

You may use AI tools. You are responsible for what you send: understand it and test it.

Your contribution is under the project's licence, GPL-3.0-or-later. You keep your copyright. Be kind and
stay with the subject; the maintainer removes what is not.
