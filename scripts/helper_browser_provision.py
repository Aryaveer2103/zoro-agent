"""D118 one-time owner provisioning of the pinned isolated browser. Never downloads anything.

The owner downloads the official Chrome for Testing linux64 archive for the exact version that
matches Zoro's Playwright (1.63.0 -> Chrome for Testing 153.0.8010.12, revision 1243), checks its
SHA-256 themselves, and runs:

  python scripts/helper_browser_provision.py --archive <chrome-linux64.zip>
      --version 153.0.8010.12 --archive-sha256 <the hash you checked>
      --licence-review "<your licence review reference>" [--distro Ubuntu]

It refuses unless the archive's SHA-256 is exactly the one given, the archive holds only plain
files and directories under `chrome-linux64/` (no links, absolute paths or `..`), and
`/opt/zoro-browser/<version>` does not exist yet. It then extracts, as WSL root, into that
directory, makes every file root-owned and not group/other-writable (directories 0755, executables
0755, other files 0644), and prints the exact `browser` record (SHA-256 of `chrome`, the manifest
SHA-256 of every file, the `--version` output) to put in the Phase 8 owner configuration. Zoro's
guest re-verifies all of it before every knight's browser starts. Then run
`scripts/helper_browser_proof.py`.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zoro.isolation.backend import linux_path  # noqa: E402

VERSION = re.compile(r"[0-9]{1,4}(\.[0-9]{1,6}){3}")
GUEST = r"""
import hashlib,json,os,pathlib,shutil,subprocess,sys,zipfile
p=json.load(sys.stdin)
final=pathlib.Path('/opt/zoro-browser')/p['version'];partial=final.with_name(final.name+'.partial')
if final.exists():
    raise SystemExit('refused: '+str(final)+' already exists')
shutil.rmtree(partial,ignore_errors=True)
partial.mkdir(parents=True,mode=0o755)
os.chmod('/opt/zoro-browser',0o755)
with zipfile.ZipFile(p['archive']) as archive:
    for info in archive.infolist():
        target=partial/info.filename
        if info.is_dir():
            target.mkdir(parents=True,exist_ok=True,mode=0o755);continue
        target.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
        with archive.open(info) as source,open(target,'xb') as out:
            shutil.copyfileobj(source,out)
        os.chmod(target,0o755 if (info.external_attr>>16)&0o111 else 0o644)
entries={}
for path in sorted(partial.rglob('*')):
    os.chown(path,0,0,follow_symlinks=False)
    if path.is_dir():
        os.chmod(path,0o755)
    elif path.is_file():
        entries[path.relative_to(partial).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    else:
        raise SystemExit('refused: not a plain file '+str(path))
os.chown(partial,0,0);os.chmod(partial,0o755)
binary=partial/'chrome-linux64'/'chrome'
if 'chrome-linux64/chrome' not in entries:
    raise SystemExit('refused: no chrome-linux64/chrome')
version=subprocess.run([str(binary),'--version'],capture_output=True,timeout=60,check=True)
partial.rename(final)
text=''.join(f'{k}\0{v}\n' for k,v in sorted(entries.items()))
print(json.dumps({'version':p['version'],'version_output':version.stdout.decode().strip(),
    'sha256':entries['chrome-linux64/chrome'],
    'manifest_sha256':hashlib.sha256(text.encode()).hexdigest(),
    'licence_review':p['licence_review']}))
"""


def check_archive(path: Path, expected: str) -> None:
    """Refuse a wrong hash or any entry that is not a plain file/dir under chrome-linux64/."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != expected.lower():
        raise SystemExit("refused: the archive's SHA-256 is not the one you checked")
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            name = info.filename
            mode = (info.external_attr >> 16) & 0o170000
            if (
                not name.startswith("chrome-linux64/")
                or name.startswith("/")
                or "\\" in name
                or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
                or mode not in {0, 0o100000, 0o040000}
            ):
                raise SystemExit(f"refused: archive entry {name!r} is not a plain file or folder")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--licence-review", required=True)
    parser.add_argument("--distro", default="Ubuntu")
    args = parser.parse_args()
    if not VERSION.fullmatch(args.version) or not re.fullmatch(
        r"[0-9a-fA-F]{64}", args.archive_sha256
    ):
        raise SystemExit("refused: give an exact version (a.b.c.d) and a SHA-256")
    archive = args.archive.resolve()
    check_archive(archive, args.archive_sha256)
    wsl = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/wsl.exe")
    payload = {
        "archive": linux_path(archive),
        "version": args.version,
        "licence_review": args.licence_review,
    }
    result = subprocess.run(
        [
            wsl,
            "--distribution",
            args.distro,
            "--user",
            "root",
            "--exec",
            "/usr/bin/python3",
            "-I",
            "-c",
            GUEST,
        ],
        input=json.dumps(payload).encode(),
        capture_output=True,
        check=False,
    )
    if result.returncode:
        print(result.stderr.decode(errors="replace")[-2000:], file=sys.stderr)
        return 1
    record = json.loads(result.stdout)
    print('Add this under "browser" in your Phase 8 configuration, then run the proof:')
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
