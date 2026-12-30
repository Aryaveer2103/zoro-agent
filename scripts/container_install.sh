#!/usr/bin/env bash
# Tests install.sh from nothing in a clean container. Usage: scripts/container_install.sh IMAGE TARBALL
# The container is removed afterwards; the image is not touched. No GPU, no display, no keys.
set -euo pipefail
image="$1" tarball="$(realpath "$2")"
docker run --rm -i --memory 4g -v "$tarball:/zoro.tar.gz:ro" "$image" bash -s <<'INSIDE'
set -euo pipefail
step() { printf '\n== %s\n' "$*"; }
. /etc/os-release; step "$PRETTY_NAME"
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null; apt-get install -y -qq --no-install-recommends curl ca-certificates tar gzip gawk >/dev/null 2>&1
elif command -v pacman >/dev/null; then pacman -Syu --noconfirm --noprogressbar curl tar gzip gawk >/dev/null 2>&1
else dnf install -y -q curl tar gzip gawk util-linux >/dev/null 2>&1; fi
useradd -m person
mkdir /tmp/x && tar -xzf /zoro.tar.gz -C /tmp/x --strip-components=1 && cp /tmp/x/install.sh /install.sh && chmod 755 /install.sh && rm -r /tmp/x
as() { runuser -u person -- env HOME=/home/person PATH=/home/person/.local/bin:/usr/bin:/bin "$@"; }

step "as root it refuses"; ! bash /install.sh --from /zoro.tar.gz || exit 10
step "without the system packages: the terminal program"
as bash /install.sh --from /zoro.tar.gz --no-browser --no-voice | tee /tmp/first.txt
grep -q "The window is not installed yet" /tmp/first.txt
as zoro --help >/dev/null
said="$(as zoro-shell 2>&1 || true)"; echo "$said"
grep -q "WebKitGTK" <<<"$said" || exit 11
as zoro powers | head -3

step "the printed command, then an update"
command="$(sed -n 's/^  sudo //p' /tmp/first.txt | head -1)"
echo "$command"
case "$command" in
  apt*) apt-get ${command#apt } -y -qq >/tmp/sys.txt 2>&1 ;;
  dnf*) $command -y -q >/tmp/sys.txt 2>&1 ;;
  pacman*) $command --noconfirm --noprogressbar >/tmp/sys.txt 2>&1 ;;
esac || { tail -20 /tmp/sys.txt; exit 12; }
# The next release has a longer script: the running one must not go on reading in it.
mkdir /tmp/next && tar -xzf /zoro.tar.gz -C /tmp/next
next="$(echo /tmp/next/*)"
{ head -1 "$next/install.sh"; for i in $(seq 40); do echo "# line $i: rm echo stop exit 99"; done; tail -n +2 "$next/install.sh"; } >/tmp/longer
cp /tmp/longer "$next/install.sh" && tar -czf /next.tar.gz -C /tmp/next . --transform 's,^\./,,' && chmod 644 /next.tar.gz
as zoro update --from /next.tar.gz --no-voice >/tmp/second.txt 2>/tmp/second.err || { cat /tmp/second.*; exit 13; }
cat /tmp/second.txt; test ! -s /tmp/second.err || { cat /tmp/second.err; exit 14; }
[ "$(sha256sum </tmp/longer)" = "$(sha256sum </home/person/.local/share/zoro-agent/install.sh)" ] || exit 15
grep -q "Start it from the applications menu" /tmp/second.txt
test "$(ls /home/person/.local/share/zoro-agent/versions | wc -l)" = 1
test -f /home/person/.local/share/applications/zoro-agent.desktop

step "the browser opens a page and the voice packages load"
as env PLAYWRIGHT_BROWSERS_PATH=/home/person/.local/share/zoro-agent/browsers \
  /home/person/.local/share/zoro-agent/current/venv/bin/python - <<'PY'
import faster_whisper, kokoro_onnx
try:
    import sounddevice
except Exception as exc:  # Found, but a container has no sound server; a missing library is OSError.
    assert type(exc).__name__ == "PortAudioError", exc
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(args=["--no-sandbox"])  # A container has no user namespaces.
    page = browser.new_page(); page.set_content("<title>hello</title>"); assert page.title() == "hello"
    browser.close()
print("browser and voice: ok")
PY

step "size and removal"
du -sm /home/person/.local/share/zoro-agent | cut -f1
as zoro uninstall
test ! -e /home/person/.local/share/zoro-agent && test ! -e /home/person/.local/bin/zoro
echo "CONTAINER OK: $PRETTY_NAME"
INSIDE
