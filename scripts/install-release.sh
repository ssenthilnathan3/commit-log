#!/usr/bin/env sh
set -eu

REPO="ssenthilnathan3/commit-log"
TMPDIR="$(mktemp -d)"
trap 'rm -rf "$TMPDIR"' EXIT

WHEEL_URL="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" | python3 -c 'import json,sys; data=json.load(sys.stdin); wheel=next(a["browser_download_url"] for a in data["assets"] if a["name"].endswith(".whl")); print(wheel)')"
curl -fsSL "$WHEEL_URL" -o "$TMPDIR/commit-log.whl"
python3 -m pip install "$TMPDIR/commit-log.whl"
