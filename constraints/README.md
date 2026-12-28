# uv tool distribution constraints

These files are generated from the existing `uv.lock`, with **uv 0.12.3**.
Run from the repository root using the existing Python environment:

```powershell
.venv/Scripts/python scripts/export_uv_constraints.py
.venv/Scripts/python scripts/export_uv_constraints.py --check
```

The second command exits nonzero on drift and writes nothing. The wrapper uses:

```powershell
uv export --locked --offline --no-dev --extra window --extra nvidia --no-default-groups --no-emit-local --no-hashes --no-header --no-annotate
```

It writes UTF-8 without BOM, LF, a stable header and the universal lock export.
`--locked` checks pyproject/lock consistency and refuses to update the lock.
No default/dev groups, `jev` extra, root/editable/local requirement or
build dependency is emitted. Shared runtime dependencies remain selected even
if also used by development tools. Environment markers are preserved; the lock
requires Python >=3.12. Marker coverage is not a claim of wheel availability on
every architecture or future Python release.

`uv-tool-overrides.txt` carries the lock's `[tool.uv].override-dependencies`, because `uv tool
install` does not inherit them. There are none since D160 removed openWakeWord; the file stays so
that the install command and its checks do not change.

The extras `nvidia` (D163) and `window` (the Linux window, compiled against the system's GTK) are
pinned here too, so that `".[window]"` installs the tested versions. A constraint installs nothing by
itself.

Use the files and source from the same downloaded snapshot or checkout:

```powershell
uv tool install --constraints constraints/uv-tool.txt --overrides constraints/uv-tool-overrides.txt .
```

For a Git URL, use the same revision as the local constraints snapshot:

```powershell
uv tool install --constraints constraints/uv-tool.txt --overrides constraints/uv-tool-overrides.txt git+https://github.com/Aryaveer2103/zoro-agent@REVIEWED_COMMIT
```

Replace `REVIEWED_COMMIT` with the owner-accepted source commit. Do not pair
constraints from one revision with unpinned remote HEAD. No commit is created
by generation. The owner stages/commits the generated files after review.

The Windows installer is a separate channel: it uses `uv sync --frozen --no-dev
--no-editable` and uv.lock's artifact hashes plus pinned CPython 3.12.13. The
tool channel pins dependency **versions**, resolves package metadata independently
and does not provide lockfile artifact-hash or build-backend equivalence. The
Part A fixture checks resolution against actual installed dependency metadata,
with synthetic wheels and an isolated tool environment. Real package wheels,
Git transport and clean-machine acceptance remain Phase T if the offline cache
is incomplete. No hosted/local model, speech model or user tool installation is
needed for Part A.
