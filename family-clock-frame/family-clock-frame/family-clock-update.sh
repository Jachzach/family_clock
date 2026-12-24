#!/bin/bash
# Software updates for the family clock frame, started from the settings page (no SSH needed).
#
# Updates come only from releases on the public GitHub repo below that carry a file named
# family-clock-frame.zip. Nothing installs on its own: someone has to press "Install the update".
#
#   family-clock-update start      download the newest release and install it
#   family-clock-update rollback   put back the version that was installed before the last update
#   family-clock-update finish     (run at start-up) finish an update that needed a restart
#
# With SD card protection on, nothing can be installed directly, so the update is saved on the boot
# partition, protection is switched off for one restart, the update installs during that start-up,
# protection is switched back on and the frame restarts again. About 3 minutes, all on its own.
set -uo pipefail

REPO="Jachzach/family_clock"
ASSET="family-clock-frame.zip"
BOOT=/boot/firmware; [ -d "$BOOT" ] || BOOT=/boot
NEW="$BOOT/family-clock-update.zip"            # downloaded, waiting to install
CUR="$BOOT/family-clock-current.zip"           # what is installed now
OLD="$BOOT/family-clock-previous.zip"          # what was installed before (for "go back")
PROTECT="$BOOT/family-clock-update.protect"    # turn protection back on after installing
STATUS="$BOOT/family-clock-update.status"      # last result, shown on the settings page
LOCK=/run/family-clock-update.lock

say() { echo "$(date '+%Y-%m-%d %H:%M') $*" > "$STATUS"; sync; logger -t family-clock-update "$*"; echo "$*"; }
protected() { [ "$(findmnt -n -o FSTYPE /)" = overlay ]; }

check_zip() {   # a real frame update: a zip with the installer inside
  python3 - "$1" <<'EOF'
import sys, zipfile
try:
    z = zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None
    assert 'family-clock-frame/family-clock-install.sh' in z.namelist()
except Exception:
    sys.exit(1)
EOF
}

install_zip() {   # install the given zip now (protection must be off)
  local zip="$1" dir
  dir="$(mktemp -d)"
  if ! python3 -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$zip" "$dir"; then
    rm -rf "$dir"; say "Update failed: could not unpack it"; return 1
  fi
  if FC_USER="$(sed -n 's/^User=//p' /etc/systemd/system/family-clock-kiosk.service | head -1)" FC_NO_RESTART="${BOOTING:-}" \
     bash "$dir/family-clock-frame/family-clock-install.sh" >/tmp/family-clock-update.log 2>&1; then
    local v; v="$(cat "$dir/family-clock-frame/VERSION" 2>/dev/null || echo '?')"
    rm -rf "$dir"; say "Installed version $v"; return 0
  fi
  rm -rf "$dir"; say "Update failed while installing (details: /tmp/family-clock-update.log)"; return 1
}

finish() {   # install a waiting zip, keep the old one for "go back", re-protect if needed
  [ -f "$NEW" ] || return 0
  if protected; then say "Update waiting: protection is still on"; return 1; fi
  if install_zip "$NEW"; then
    [ -f "$CUR" ] && mv -f "$CUR" "$OLD"
    mv -f "$NEW" "$CUR"
  else
    rm -f "$NEW"
  fi
  sync
  if [ -f "$PROTECT" ]; then
    rm -f "$PROTECT"; sync
    raspi-config nonint enable_overlayfs && { sync; systemctl reboot; }
  fi
}

stage() {   # put a zip in place to install: now, or after one restart if protection is on
  if protected; then
    : > "$PROTECT"; sync
    say "Installing after a restart (the frame restarts twice, about 3 minutes)"
    raspi-config nonint disable_overlayfs && { sync; systemctl reboot; }
  else
    finish
  fi
}

exec 9>"$LOCK"; flock -n 9 || { echo "An update is already running"; exit 1; }
case "${1:-}" in
  start)
    url="$(python3 - "$REPO" "$ASSET" <<'EOF'
import json, sys, urllib.request
repo, asset = sys.argv[1], sys.argv[2]
req = urllib.request.Request(f'https://api.github.com/repos/{repo}/releases?per_page=20', headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'family-clock-frame'})
for r in json.load(urllib.request.urlopen(req, timeout=20)):
    if r.get('draft') or r.get('prerelease'):
        continue
    for a in r.get('assets', []):
        if a.get('name') == asset:
            print(a['browser_download_url']); sys.exit(0)
sys.exit(1)
EOF
)" || { say "Update failed: no release found on GitHub"; exit 1; }
    case "$url" in https://github.com/"$REPO"/releases/download/*) ;; *) say "Update failed: unexpected download address"; exit 1 ;; esac
    tmp="$(mktemp)"
    if ! python3 -c "import sys, urllib.request; open(sys.argv[2], 'wb').write(urllib.request.urlopen(urllib.request.Request(sys.argv[1], headers={'User-Agent': 'family-clock-frame'}), timeout=120).read())" "$url" "$tmp"; then
      rm -f "$tmp"; say "Update failed: download did not finish"; exit 1
    fi
    check_zip "$tmp" || { rm -f "$tmp"; say "Update failed: the download is not a frame update"; exit 1; }
    mv -f "$tmp" "$NEW"; sync
    stage ;;
  rollback)
    [ -f "$OLD" ] || { say "There is no earlier version to go back to"; exit 1; }
    cp -f "$OLD" "$NEW"; sync
    stage ;;
  finish)
    BOOTING=1 finish ;;   # at start-up: the clock and settings page start after this, so nothing needs restarting
  *)
    echo "Use: family-clock-update start | rollback | finish"; exit 2 ;;
esac
