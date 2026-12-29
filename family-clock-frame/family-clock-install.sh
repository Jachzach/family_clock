#!/bin/bash
# Installs or updates the family clock frame software. Run it from this folder with:
#   sudo bash family-clock-install.sh
# Safe to run again after any update: it never overwrites your settings file.
set -e
cd "$(dirname "$0")"
U="${FC_USER:-${SUDO_USER:-$(logname 2>/dev/null)}}"
[ -n "$U" ] && [ "$U" != root ] || U="$(sed -n 's/^User=//p' /etc/systemd/system/family-clock-kiosk.service 2>/dev/null | head -1)"
[ -n "$U" ] || { echo "Run this with sudo from your normal user account."; exit 1; }
CONF=/etc/family-clock/family-clock.conf

if [ "$(findmnt -n -o FSTYPE /)" = overlay ]; then
  echo "SD card protection is on, so nothing can be installed right now. Turn it off first:"
  echo "   sudo family-clock-protect off && sudo reboot"
  echo "then run this again, and afterwards:  sudo family-clock-protect on && sudo reboot"
  exit 1
fi

echo "== Clock screen"
install -m 755 family-clock-kiosk.sh /usr/local/bin/
install -d /usr/local/share/family-clock
install -m 644 family-clock-offline.html /usr/local/share/family-clock/
sed "s/<Pi user>/$U/" family-clock-kiosk.service > /etc/systemd/system/family-clock-kiosk.service
install -d -m 700 /etc/family-clock
if [ ! -f "$CONF" ]; then install -m 600 family-clock.conf "$CONF"; echo "   New settings file: fill it in with  sudo nano $CONF"; fi

echo "== Settings page (http://<frame address>:8080)"
id family-clock >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin family-clock
chown -R family-clock:family-clock /etc/family-clock; chmod 700 /etc/family-clock; chmod 600 "$CONF"
install -m 755 family-clock-settings.py /usr/local/bin/
install -m 644 family-clock-settings.service /etc/systemd/system/
install -m 755 family-clock-protect.sh /usr/local/bin/family-clock-protect
install -m 755 family-clock-update.sh /usr/local/bin/family-clock-update
install -m 644 family-clock-update@.service /etc/systemd/system/
install -m 644 VERSION /usr/local/share/family-clock/VERSION
install -m 755 90-family-clock-wifi /etc/NetworkManager/dispatcher.d/
install -m 755 family-clock-hotspot.sh /usr/local/bin/family-clock-hotspot
install -m 644 family-clock-hotspot.service /etc/systemd/system/
printf '%s\n' 'family-clock ALL=(root) NOPASSWD: /usr/bin/systemctl restart family-clock-kiosk' \
  'family-clock ALL=(root) NOPASSWD: /usr/local/bin/family-clock-protect keep settings' \
  'family-clock ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block family-clock-update@start.service' \
  'family-clock ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block family-clock-update@rollback.service' > /tmp/family-clock.sudoers
visudo -cf /tmp/family-clock.sudoers >/dev/null && install -m 440 /tmp/family-clock.sudoers /etc/sudoers.d/family-clock; rm -f /tmp/family-clock.sudoers
grep -q '^HOTSPOT_PASSWORD=' "$CONF" || printf '\n# Password for the "family-clock-setup" Wi-Fi hotspot (8+ characters). Put it on the label.\nHOTSPOT_PASSWORD=<at least 8 characters>\n' >> "$CONF"

echo "== Wi-Fi setup hotspot (Comitup)"
dpkg -s comitup >/dev/null 2>&1 || apt-get install -y comitup
# Sound: the clock's browser plays through GStreamer, which needs its ALSA plug-in to reach the HDMI speakers
for pkg in gstreamer1.0-alsa gstreamer1.0-plugins-base gstreamer1.0-plugins-good; do
  dpkg -s "$pkg" >/dev/null 2>&1 || apt-get install -y "$pkg"
done
systemctl mask dnsmasq.service >/dev/null 2>&1 || true
HP="$(sed -n 's/^HOTSPOT_PASSWORD=//p' "$CONF" | tail -1)"
if [ ${#HP} -lt 8 ] || [[ "$HP" == "<"* ]]; then
  echo "   !! No hotspot password yet: add HOTSPOT_PASSWORD to $CONF (8+ characters), then run this again."
fi
/usr/local/bin/family-clock-hotspot   # also runs at every start-up, so a changed password always takes effect

echo "== Starting"
systemctl disable getty@tty1 >/dev/null 2>&1 || true
systemctl daemon-reload
systemctl enable comitup >/dev/null 2>&1 || true
[ -n "${FC_NO_RESTART:-}" ] || systemctl restart comitup || true
systemctl enable family-clock-kiosk family-clock-settings family-clock-update@finish family-clock-hotspot >/dev/null
[ -n "${FC_NO_RESTART:-}" ] || systemctl restart family-clock-kiosk family-clock-settings   # (skipped while starting up after an update)
echo "Done (version $(cat VERSION)). The clock appears in about 30 seconds."
echo
family-clock-protect status | sed 's/^/   /'
echo "   To protect the SD card from power cuts:  sudo family-clock-protect on && sudo reboot"
