#!/usr/bin/env bash
# Bring the plugins checkout and connect on device to this release tree's channel, from payload/ (a
# generated release branch carries it), without network. See DESIGN.md "Release branches".
#
#   payload_install.sh [openpilot dir]          install what is missing or on another channel
#   payload_install.sh --check [openpilot dir]  only answer whether the plugins checkout may be used
#
# Exit 0: not a release tree with a payload, or the plugins checkout is on this channel.
# Exit 1: the checkout does not match the channel: do not run its install.sh or boot patches on this tree.
#
# Runs on every boot: when everything matches it is a few git calls and no output.

CHECK=0
if [ "$1" = "--check" ]; then CHECK=1; shift; fi
OPENPILOT_DIR="${1:-${CATPILOT_OPENPILOT_DIR:-/data/openpilot}}"
PLUGINS_DIR="${CATPILOT_PLUGINS_DIR:-/data/plugins}"
COD_DIR="${CATPILOT_COD_DIR:-/data/connect-on-device}"

BRANCH=$(timeout 10 git -C "$OPENPILOT_DIR" symbolic-ref -q --short HEAD 2>/dev/null)
case "$BRANCH" in release-?*) ;; *) exit 0 ;; esac
[ -f "$OPENPILOT_DIR/payload/manifest.json" ] || exit 0
CHANNEL="${BRANCH#release-}"  # whole names are compared: v1.0 and v1.0.1 are different channels

plugins_ok() {
  [ -f "$PLUGINS_DIR/install.sh" ] &&
    [ "$(timeout 10 git --git-dir="$PLUGINS_DIR/.git" symbolic-ref -q --short HEAD 2>/dev/null)" = "$BRANCH" ]
}

# COD's VERSION is X.Y, or X.Y-YYYY.MM.DD for a rolling release of that channel
cod_ok() {
  local version=""
  read -r version 2>/dev/null < "$COD_DIR/VERSION"
  [ "v${version%%-*}" = "$CHANNEL" ]
}

if [ "$CHECK" = "1" ]; then
  plugins_ok && exit 0
  echo "[payload] $PLUGINS_DIR is not on $BRANCH: not running its install.sh or boot patches on this tree"
  exit 1
fi

if ! { plugins_ok && cod_ok; }; then
  timeout -k 10 900 python3 -I "$OPENPILOT_DIR/payload_install.py" \
    "$OPENPILOT_DIR" "$PLUGINS_DIR" "$COD_DIR" "$CHANNEL" || echo "[payload] payload_install.py failed ($?)"
fi
plugins_ok
