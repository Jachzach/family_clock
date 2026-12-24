#!/bin/bash
# SD card protection for the family clock frame.
#
# With protection on, the SD card is read-only: everything the Pi writes goes to memory and is gone at
# the next restart, so pulling the power can't corrupt the card. Only two things are kept on purpose,
# and they are copied to the card straight away:
#   - the clock settings (when you press Save or Send to the frame)
#   - the Wi-Fi network the frame joins through the family-clock-setup hotspot
#
#   sudo family-clock-protect status    is it on?
#   sudo family-clock-protect on        turn on  (restart afterwards)
#   sudo family-clock-protect off       turn off (restart afterwards), e.g. to install or update software
#   family-clock-protect keep settings  (used by the settings page)  copy the settings onto the card
#   family-clock-protect keep wifi      (used when Wi-Fi connects)  copy the Wi-Fi networks onto the card
set -euo pipefail

CONF=/etc/family-clock/family-clock.conf
WIFI=/etc/NetworkManager/system-connections
LOCK=/run/family-clock-protect.lock

active() { [ "$(findmnt -n -o FSTYPE /)" = overlay ]; }

# Where the real (read-only) SD card is mounted while protection is on.
lower() {
  for d in /media/root-ro /overlay/lower /lower /ro; do
    if mountpoint -q "$d" && [ -d "$d/etc" ]; then echo "$d"; return; fi
  done
  findmnt -rn -t ext4 -o TARGET | while read -r d; do
    if [ "$d" != / ] && [ -d "$d/etc/family-clock" ]; then echo "$d"; break; fi
  done
}

keep() {
  if ! active; then sync; return 0; fi
  L="$(lower)"
  [ -n "$L" ] || { echo "Could not find the SD card under the protection layer" >&2; exit 1; }
  exec 9>"$LOCK"; flock 9
  mount -o remount,rw "$L"
  trap 'sync; mount -o remount,ro "$L" || true' EXIT
  case "$1" in
    settings)
      install -d -m 700 -o family-clock -g family-clock "$L/etc/family-clock"
      cp -p "$CONF" "$L$CONF.new"; sync
      mv -f "$L$CONF.new" "$L$CONF" ;;
    wifi)
      install -d -m 700 "$L$WIFI"
      rm -rf "$L$WIFI.new"; cp -a "$WIFI" "$L$WIFI.new"; sync
      rm -rf "$L$WIFI.old"; mv "$L$WIFI" "$L$WIFI.old"; mv "$L$WIFI.new" "$L$WIFI"; rm -rf "$L$WIFI.old" ;;
    *) echo "keep what? settings or wifi" >&2; exit 2 ;;
  esac
  echo "Kept $1 on the SD card"
}

case "${1:-status}" in
  status)
    if active; then
      echo "SD card protection is ON (the card is read-only)"
      if [ -n "$(lower)" ]; then echo "Saving settings and Wi-Fi onto the card: works"
      else echo "!! Saving settings and Wi-Fi onto the card: NOT working (changes are lost at restart)"; fi
    else
      echo "SD card protection is OFF"
    fi
    if raspi-config nonint get_overlay_conf >/dev/null 2>&1; then echo "After the next restart: ON"; else echo "After the next restart: OFF"; fi
    free -m | awk 'NR==2{printf "Memory free for the clock: %s MB of %s MB\n", $7, $2}' ;;
  on)
    sync
    raspi-config nonint enable_overlayfs
    echo "Protection turns on at the next restart:  sudo reboot" ;;
  off)
    raspi-config nonint disable_overlayfs
    echo "Protection turns off at the next restart:  sudo reboot" ;;
  keep)
    keep "${2:-}" ;;
  *)
    echo "Use: family-clock-protect status | on | off"; exit 2 ;;
esac
