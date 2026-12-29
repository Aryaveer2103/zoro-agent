# Contributing

Small, clear changes are accepted fastest.

- **A bug:** open an issue with the steps. Remove private text first.
- **A bigger idea:** open an issue before you write code.
- **A new ability:** try a [plugin](docs/PLUGINS.md) first. It needs no change here and runs in its own sandbox.
- **Reports from GNOME, KDE and Windows** help most right now.

## Make a change

1. Set up as in the [developer guide](docs/DEVELOPER.md). Read "Rules that hold everywhere" there; they protect the people who
   use Zoro, and a change that weakens one is not accepted.
2. Write a test that fails without your change.
3. Run the offline tests, ruff and mypy.
4. Say in the pull request what you tried by hand, and on which system.

A new dependency needs a good reason and a licence that fits the GPL. Run `scripts/licences.py` and
`scripts/export_uv_constraints.py` after changing one.

AI tools are welcome. You are responsible for what you send: understand it and test it.

Contributions are under the project's licence, GPL-3.0-or-later. You keep your copyright. Be kind and stay with the subject.
