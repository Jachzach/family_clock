#!/bin/bash
# Family clock: keeps the "family-clock-setup" Wi-Fi hotspot's password the same as HOTSPOT_PASSWORD in
# /etc/family-clock/family-clock.conf. Runs at every start-up just before Comitup (the Wi-Fi setup tool),
# and from the installer.
#  - Writes the name and password into /etc/comitup.conf if they differ.
#  - Removes any saved hotspot profile, so Comitup makes it again with this password. (Comitup reuses a saved
#    hotspot, which is how an old password could stick around after the settings changed.)
CONF=/etc/family-clock/family-clock.conf
CC=/etc/comitup.conf
NAME=family-clock-setup

HP="$(sed -n 's/^HOTSPOT_PASSWORD=//p' "$CONF" 2>/dev/null | tail -1)"
if [ ${#HP} -lt 8 ] || [ ${#HP} -gt 63 ] || [[ "$HP" == "<"* ]]; then
  echo "No usable HOTSPOT_PASSWORD in $CONF (8 to 63 characters); the hotspot is left as it is."
  exit 0
fi
touch "$CC"
if ! grep -qxF "ap_name: $NAME" "$CC" || ! grep -qxF "ap_password: $HP" "$CC"; then
  sed -i '/^[#[:space:]]*ap_name:/d; /^[#[:space:]]*ap_password:/d' "$CC"
  printf 'ap_name: %s\nap_password: %s\n' "$NAME" "$HP" >> "$CC"
  echo "Hotspot name and password updated."
fi
chmod 600 "$CC"

# Saved hotspot profiles (Wi-Fi connections in access-point mode), whatever they were called before
nmcli -t -f NAME,TYPE connection show 2>/dev/null | while IFS=: read -r n t; do
  [ "$t" = 802-11-wireless ] || continue
  [ "$(nmcli -g 802-11-wireless.mode connection show "$n" 2>/dev/null)" = ap ] || continue
  nmcli connection delete "$n" >/dev/null 2>&1 && echo "Removed the saved hotspot \"$n\" (Comitup makes it again)."
done
exit 0
