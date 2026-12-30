#!/usr/bin/env bash
# Installs, updates or removes Zoro for the current user on Linux, with everything it needs.
#
#   curl -fsSL https://raw.githubusercontent.com/Aryaveer2103/zoro-agent/main/install.sh | bash
#
# What it does, in order:
#   0. if system packages are missing (GTK, WebKitGTK, PortAudio, Bubblewrap, ...), it shows the
#      command and starts your system's own installer, which asks for your password. Nothing else
#      runs with more rights than yours. --no-system leaves this out;
#   1. downloads uv (one pinned version, checked against the SHA-256 below);
#   2. downloads Zoro's newest release and checks it against its published SHA-256;
#   3. installs Python 3.12 and the exact packages of uv.lock, with the tools that build some of
#      them and Zoro itself (each package and tool is checked by its hash);
#   4. downloads the browser that Zoro controls (Chromium, by Playwright, over HTTPS; Playwright
#      publishes no checksum for it);
#   5. adds the commands to ~/.local/bin and an entry to the applications menu;
#   6. downloads the voice files (870 MB; each one is checked by its
#      SHA-256) and opens the window. --no-voice and --no-start leave these out.
# Everything lives in one folder. It asks for no key, opens no folder and changes no setting.

set -euo pipefail

NAME="Zoro"
REPOSITORY="Aryaveer2103/zoro-agent"
UV_VERSION="0.12.3"
UV_SHA256="600cf9a742aca00d292673b16b5acffaa7b8c269a364ad0c2e79498dcb1fe101"
COMMANDS="zoro zoro-shell zoro-models zoro-voice-setup"
MARKER="# Made by the zoro-agent installer"

: "${HOME:?HOME is not set}"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
ROOT="${ZORO_INSTALL_DIR:-$DATA/zoro-agent}"
BIN="$HOME/.local/bin"
MENU="$DATA/applications/zoro-agent.desktop"
SERVICE="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/zoro-background.service"
PERSON_DATA="$DATA/Zoro"

say() { printf '%s\n' "$*"; }
stop() { printf 'Zoro was not changed: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<EOF
Installs $NAME for the current user. Usage: install.sh [options]
  --update          get the newest release (your data and settings stay)
  --uninstall       remove $NAME (your data stays; add --delete-data to remove it too)
  --from PATH       install from a folder or a .tar.gz on this computer instead of GitHub
  --version TAG     install this release, for example v1.0.0-alpha.9
  --no-window       only the terminal commands
  --no-browser      do not download the browser now
  --no-voice        do not download the voice files now
  --no-system       do not install missing system packages; only say which command does
  --no-start        do not open the window at the end
EOF
}

# The command for the packages that the window, the voice and the browser need from the system.
system_command() {
  local id="" grim="" layer="" layer_debian=""
  # Pictures of a window, and Zoro on the desktop, on the two desktops where it can work in apps.
  if command -v Hyprland >/dev/null || command -v sway >/dev/null; then
    grim=" grim"
    layer=" gtk4-layer-shell"
    # Ubuntu 24.04 does not have it, and one unknown name would stop the whole command.
    if apt-cache show gir1.2-gtk4layershell-1.0 >/dev/null 2>&1; then layer_debian=" gir1.2-gtk4layershell-1.0"; fi
  fi
  [ -r /etc/os-release ] && id="$(. /etc/os-release && printf '%s %s' "${ID:-}" "${ID_LIKE:-}")"
  case " $id " in
    *" arch "*) say "sudo pacman -S --needed gcc pkgconf cairo gobject-introspection gtk3 webkit2gtk-4.1 at-spi2-core portaudio bubblewrap nss alsa-lib$grim$layer" ;;
    *" fedora "* | *" rhel "*) say "sudo dnf install gcc pkgconf-pkg-config cairo-gobject-devel gobject-introspection-devel glib2-devel gtk3 webkit2gtk4.1 at-spi2-core portaudio bubblewrap nss alsa-lib$grim$layer" ;;
    *" debian "* | *" ubuntu "*) say "sudo apt install gcc pkg-config libcairo2-dev libgirepository-2.0-dev gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-atspi-2.0 libportaudio2 bubblewrap libnss3 libgbm1 libasound2t64$grim$layer_debian" ;;
    *) say "(install GTK 3, WebKitGTK 4.1, AT-SPI, PortAudio, Bubblewrap, a C compiler, pkg-config and the development files of cairo and GObject Introspection 2.0)" ;;
  esac
}

can_build_window() {
  command -v pkg-config >/dev/null && { command -v cc >/dev/null || command -v gcc >/dev/null; } &&
    pkg-config --exists girepository-2.0 cairo cairo-gobject
}

# Looks for the things themselves, not for package names, which differ between systems.
system_complete() {
  can_build_window && command -v bwrap >/dev/null || return 1
  if command -v Hyprland >/dev/null || command -v sway >/dev/null; then
    command -v grim >/dev/null || return 1
  fi
  local libraries name
  libraries="$(PATH="$PATH:/usr/sbin:/sbin" ldconfig -p 2>/dev/null)" || return 1
  for name in libgtk-3.so.0 libwebkit2gtk-4.1.so.0 libatspi.so.0 libportaudio.so.2 libnss3.so libasound.so.2; do
    case "$libraries" in *"$name"*) ;; *) return 1 ;; esac
  done
  for name in Gtk-3.0 WebKit2-4.1 Atspi-2.0; do
    compgen -G "/usr/lib*/girepository-1.0/$name.typelib" >/dev/null ||
      compgen -G "/usr/lib/*/girepository-1.0/$name.typelib" >/dev/null || return 1
  done
}

# Whether a person is there to type a password. The script itself may come through a pipe.
has_terminal() { (: </dev/tty) 2>/dev/null; }

get_system_packages() {
  [ "$SYSTEM" = yes ] && [ "$WINDOW" = yes ] || return 0
  ! system_complete || return 0
  local wanted words
  wanted="$(system_command)"
  case "$wanted" in "sudo "*) ;; *) return 0 ;; esac
  command -v sudo >/dev/null && has_terminal || return 0
  say "$NAME needs a few packages of your system. Your system asks for your password:"
  say "  $wanted"
  say ""
  read -ra words <<<"$wanted"
  if [ "${words[1]}" = apt ]; then sudo apt update </dev/tty || true; fi
  "${words[@]}" </dev/tty || say "They were not installed. $NAME goes on without them."
}

get_voice() {
  [ "$VOICE" = yes ] && [ "$WINDOW" = yes ] || return 0
  say "Getting the voice files. Everything else is ready; Ctrl+C skips this."
  local result=0
  trap : INT
  "$ROOT/current/venv/bin/zoro-voice-setup" || result=$?
  trap - INT
  [ "$result" = 0 ] || VOICE=missing
}

# The first time the window opens by itself, on a desktop and with a person there.
open_window() {
  [ "$START" = yes ] && [ "$FIRST" = yes ] && [ "$WINDOW" = yes ] || return 0
  [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ] && has_terminal || return 0
  setsid "$BIN/zoro-shell" </dev/null >/dev/null 2>&1 &
  say "The window opens now."
}

fetch() { curl -fsSL --proto '=https' --retry 3 -o "$2" "$1"; }

check_sha256() { [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$2" ]; }

get_uv() {
  UV="$ROOT/uv/uv"
  if [ -x "$UV" ] && [ "$("$UV" --version | cut -d' ' -f2)" = "$UV_VERSION" ]; then return; fi
  say "Getting uv $UV_VERSION"
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz" "$TEMP/uv.tar.gz" ||
    stop "uv could not be downloaded; check the connection"
  check_sha256 "$TEMP/uv.tar.gz" "$UV_SHA256" || stop "the uv download does not match its pinned SHA-256"
  mkdir -p "$ROOT/uv"
  tar -xzf "$TEMP/uv.tar.gz" -C "$ROOT/uv" --strip-components=1
}

newest_release() {
  fetch "https://api.github.com/repos/$REPOSITORY/releases?per_page=1" "$TEMP/releases.json" || return 1
  grep -o '"tag_name": *"[^"]*"' "$TEMP/releases.json" | head -1 | cut -d'"' -f4
}

# Leaves the unpacked source in $SOURCE.
get_source() {
  SOURCE="$TEMP/source"
  mkdir -p "$SOURCE"
  if [ -n "$FROM" ]; then
    if [ -d "$FROM" ]; then
      for part in pyproject.toml uv.lock README.md LICENSE install.sh src installer; do
        [ -e "$FROM/$part" ] || stop "$FROM has no $part"
        cp -r "$FROM/$part" "$SOURCE/"
      done
    else
      tar -xzf "$FROM" -C "$SOURCE" --strip-components=1 || stop "$FROM is not a .tar.gz"
    fi
  else
    [ -n "$TAG" ] || TAG="$(newest_release)" || true
    [ -n "$TAG" ] || stop "GitHub did not name a release; try again later"
    [[ "$TAG" =~ ^v[0-9A-Za-z.-]+$ ]] || stop "that is not a release name: $TAG"
    local file="zoro-agent-${TAG#v}.tar.gz" base="https://github.com/$REPOSITORY/releases/download/$TAG"
    say "Getting $NAME $TAG"
    fetch "$base/$file" "$TEMP/$file" || stop "release $TAG could not be downloaded"
    fetch "$base/$file.sha256" "$TEMP/$file.sha256" || stop "the checksum of $TAG could not be downloaded"
    check_sha256 "$TEMP/$file" "$(cut -d' ' -f1 <"$TEMP/$file.sha256")" ||
      stop "the download does not match its published SHA-256"
    tar -xzf "$TEMP/$file" -C "$SOURCE" --strip-components=1
  fi
  [ -f "$SOURCE/uv.lock" ] || stop "that source is not complete"
}

write_command() {
  local target="$BIN/$1"
  if [ -e "$target" ] && ! grep -qF "$MARKER" "$target"; then
    say "Left alone: $target is not from this installer. Start it with $ROOT/current/venv/bin/$1"
    return
  fi
  cat >"$target" <<EOF
#!/bin/sh
$MARKER
export PLAYWRIGHT_BROWSERS_PATH="\${PLAYWRIGHT_BROWSERS_PATH:-$ROOT/browsers}"
exec "$ROOT/current/venv/bin/$1" "\$@"
EOF
  chmod 755 "$target"
}

window_works() {
  "$1/venv/bin/python" - 2>/dev/null <<'EOF'
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gtk, WebKit2
EOF
}

# Whether a program of this version is running. The next update removes what was in use.
in_use() { grep -qsaF "$1/" /proc/[0-9]*/cmdline /proc/[0-9]*/maps; }

install_zoro() {
  local free extras=()
  mkdir -p "$ROOT" "$BIN"
  free="$(df -Pk "$ROOT" | awk 'NR==2 {print $4}')"
  [ "$free" -gt 3000000 ] || stop "it needs 3 GB of free space in $ROOT"
  [ -L "$ROOT/current" ] || FIRST=yes
  get_system_packages
  get_uv
  get_source
  if [ "$WINDOW" = yes ]; then
    if can_build_window; then extras=(--extra window); else WINDOW=missing; fi
  fi

  # A new folder for every version: until the last step the old one keeps working.
  local new
  new="$ROOT/versions/$(date +%Y%m%d%H%M%S)-$$"
  mkdir -p "$new"
  UNFINISHED="$new"
  mv "$SOURCE" "$new/app"
  say "Installing Python and the packages (about 700 MB on disk)"
  export UV_PYTHON_INSTALL_DIR="$ROOT/python" UV_PROJECT_ENVIRONMENT="$new/venv" UV_NO_CONFIG=1
  # Three steps, so that the tools which build a package are locked and checked too: first those
  # tools, then the library that PyGObject is built against, then everything else.
  local step sync=("$UV" sync --quiet --frozen --no-dev --managed-python --python 3.12 --project "$new/app")
  for step in "--only-group build" \
    "--group build --no-install-project --no-install-package pygobject --no-build-isolation" \
    "--group build --no-editable --no-build-isolation"; do
    [ "$step" = "--only-group build" ] || step="$step ${extras[*]}"
    # shellcheck disable=SC2086  # The words of a step are separate options.
    PATH="$new/venv/bin:$PATH" "${sync[@]}" $step || stop "the packages could not be installed; see above"
  done
  "$new/venv/bin/zoro" --help >/dev/null || stop "the installed program does not start"
  if [ "$WINDOW" = yes ] && ! window_works "$new"; then WINDOW=missing; fi
  if [ "$BROWSER" = yes ]; then
    say "Getting the browser that $NAME controls"
    PLAYWRIGHT_BROWSERS_PATH="$ROOT/browsers" "$new/venv/bin/python" -m playwright install chromium \
      >"$TEMP/browser.log" 2>&1 ||
      { tail -5 "$TEMP/browser.log" >&2; stop "the browser could not be downloaded"; }
  fi

  ln -sfn "$new" "$ROOT/current.new"
  mv -T "$ROOT/current.new" "$ROOT/current"
  UNFINISHED=""
  # The background service, only if the person switched it on: go on with the new version.
  if [ -f "$SERVICE" ]; then systemctl --user try-restart zoro-background.service 2>/dev/null || true; fi
  # A new file in place of the old one: bash may still be reading the old one right now.
  cp "$new/app/install.sh" "$ROOT/install.sh.new"
  chmod 755 "$ROOT/install.sh.new"
  mv -T "$ROOT/install.sh.new" "$ROOT/install.sh"
  for old in "${ROOT:?}"/versions/*; do
    if [ "$old" = "$new" ]; then continue; fi
    if in_use "$old"; then
      say "$NAME is still running. Open it again from the menu: then the new version takes over."
    else
      rm -rf -- "${old:?}"
    fi
  done
  for command in $COMMANDS; do write_command "$command"; done
  if [ "$WINDOW" = yes ]; then
    mkdir -p "$(dirname "$MENU")"
    cat >"$MENU" <<EOF
[Desktop Entry]
$MARKER
Type=Application
Name=$NAME
Comment=A computer assistant that asks before it changes anything
Exec="$BIN/zoro-shell"
Icon=$ROOT/current/app/installer/icon.svg
Categories=Utility;
Terminal=false
EOF
  fi
  get_voice
  report
  open_window
}

report() {
  say ""
  say "$NAME is installed in $ROOT"
  if [ "$WINDOW" = yes ]; then
    say "Start it from the applications menu, or with: zoro-shell"
  else
    say "Start it in a terminal with: zoro --model groq:openai/gpt-oss-20b \"your question\""
  fi
  if [ "$WINDOW" = missing ]; then
    say ""
    say "The window is not installed yet, because system packages are missing. Run"
    say "  $(system_command)"
    say "and then"
    say "  $ROOT/install.sh --update"
  fi
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) say ""; say "$BIN is not in your PATH. Add it, or type the whole path: $BIN/zoro" ;;
  esac
  say ""
  if [ "$VOICE" = missing ]; then say "The voice files are not here yet. Get them with: zoro-voice-setup"; fi
  if [ "$WINDOW" = yes ] && [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]; then
    say "Speak: press Ctrl+Alt+V while $NAME runs, and again when you have finished."
  fi
  say "Next: choose a model in the window, or with: zoro-models add groq"
  say "Update: zoro update     Remove: zoro uninstall"
}

uninstall() {
  [ -f "$ROOT/install.sh" ] && [ -L "$ROOT/current" ] || stop "there is no $NAME from this installer in $ROOT"
  if [ "$DELETE_DATA" = yes ] && [ -d "$PERSON_DATA" ]; then
    local answer=""
    printf 'Delete your memory, settings, undo history and receipts in %s? Type yes: ' "$PERSON_DATA"
    read -r answer </dev/tty || true
    if [ "$answer" = yes ]; then
      rm -rf -- "${PERSON_DATA:?}"
      say "Your data is deleted."
    else
      say "Your data stays."
    fi
  fi
  if [ -f "$SERVICE" ] && grep -qF "zoro.background.waiting" "$SERVICE"; then
    systemctl --user disable --now zoro-background.service 2>/dev/null || true
    rm -f -- "${SERVICE:?}"
  fi
  for command in $COMMANDS; do
    if [ -f "$BIN/$command" ] && grep -qF "$MARKER" "$BIN/$command"; then
      rm -f -- "${BIN:?}/${command:?}"
    fi
  done
  if [ -f "$MENU" ] && grep -qF "$MARKER" "$MENU"; then rm -f -- "${MENU:?}"; fi
  # Only the parts this installer made; the folder itself goes only when nothing else is in it.
  for part in uv python browsers versions current install.sh; do
    rm -rf -- "${ROOT:?}/${part:?}"
  done
  rmdir -- "$ROOT" 2>/dev/null || say "Other files were left in $ROOT"
  say "$NAME is removed."
  [ ! -d "$PERSON_DATA" ] || say "Your data is still in $PERSON_DATA. Model keys stay in your keyring."
}

clean_up() {
  if [ -n "${UNFINISHED:-}" ]; then rm -rf -- "${UNFINISHED:?}"; fi
  if [ -n "${TEMP:-}" ]; then rm -rf -- "${TEMP:?}"; fi
}

main() {
  ACTION=install FROM="" TAG="" WINDOW=yes BROWSER=yes DELETE_DATA=no UNFINISHED=""
  VOICE=yes SYSTEM=yes START=yes FIRST=no TEMP=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --update) ACTION=update ;;
      --uninstall) ACTION=uninstall ;;
      --delete-data) DELETE_DATA=yes ;;
      --from) [ $# -gt 1 ] || stop "--from needs a path"; FROM="$(realpath -- "$2")"; shift ;;
      --version) [ $# -gt 1 ] || stop "--version needs a release name"; TAG="$2"; shift ;;
      --no-window) WINDOW=no ;;
      --no-browser) BROWSER=no ;;
      --no-voice) VOICE=no ;;
      --no-system) SYSTEM=no ;;
      --no-start) START=no ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; exit 2 ;;
    esac
    shift
  done
  [ "$(uname -s)" = Linux ] || stop "this installer is for Linux. Windows is experimental: see the README"
  [ "$(id -u)" -ne 0 ] || stop "run it as yourself, not as root"
  if [ "$ACTION" = uninstall ]; then uninstall; return; fi
  [ "$(uname -m)" = x86_64 ] || stop "only 64-bit Intel and AMD computers are supported so far"
  for tool in curl tar gzip sha256sum awk df realpath; do
    command -v "$tool" >/dev/null || stop "it needs the program $tool"
  done
  TEMP="$(mktemp -d)"
  trap clean_up EXIT
  install_zoro
}

# The whole file is read before anything runs: a download that broke off does nothing. Both words
# on one line: after an update this file is another one, and nothing of that may run.
main "$@"; exit
