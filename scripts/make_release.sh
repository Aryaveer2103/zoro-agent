#!/usr/bin/env bash
# Makes zoro-agent-VERSION.tar.gz and its .sha256 from a tag or commit. Usage: make_release.sh TAG FOLDER
set -euo pipefail
tag="$1" folder="$(mkdir -p "$2" && realpath "$2")"
name="zoro-agent-${tag#v}"
git archive --format=tar --prefix="$name/" "$tag" | gzip -n -9 >"$folder/$name.tar.gz"
(cd "$folder" && sha256sum "$name.tar.gz" >"$name.tar.gz.sha256" && cat "$name.tar.gz.sha256")
