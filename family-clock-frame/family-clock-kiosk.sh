#!/bin/bash
# Family clock screen: shows the public clock page full screen with cog (WPE WebKit).
#  - Settings come from /etc/family-clock/family-clock.conf (read by the system service) and are
#    handed to the page in its address every start, so a power cut never loses them.
#  - For the first 90 seconds the dial shows this frame's IP address and its settings page address.
#  - No internet for about a minute: shows a "Set up Wi-Fi" screen instead (see family-clock-offline.html).
#  - The clock page reloads itself when it is updated on GitHub; this script also refreshes once a day after 4 am.
PAGE="https://jachzach.github.io/family_clock/"
OFFLINE="/usr/local/share/family-clock/family-clock-offline.html"
HOTSPOT="family-clock-setup"
# The service hands this script a "wake alarm" permission that WebKit's sandbox refuses: drop it for cog.
COG=(setpriv --inh-caps=-all --ambient-caps=-all cog -P drm --platform-params=renderer=gles)
# Sound: turn on Web Audio and let it play without a tap (the frame has no touch screen). Only settings this
# version of cog knows are passed, so an older one still starts.
WEBSET="$(cog --help-websettings 2>/dev/null)"
grep -q -- '--enable-webaudio' <<<"$WEBSET" && COG+=(--enable-webaudio=true)
grep -q -- '--media-playback-requires-user-gesture' <<<"$WEBSET" && COG+=(--media-playback-requires-user-gesture=false)

online()  { curl -s --head --max-time 10 "$PAGE" >/dev/null; }
# The Wi-Fi network the frame is on, if any. Its own setup hotspot doesn't count.
wifi_name() { nmcli -t -f active,ssid dev wifi 2>/dev/null | awk -F: -v h="$HOTSPOT" '$1=="yes" && $2!=h {print $2; exit}'; }
# While the frame is the hotspot, its address on it: the page to type if a phone doesn't open it by itself.
hotspot_ip() {
  local con; con="$(nmcli -t -f NAME,TYPE connection show --active 2>/dev/null | awk -F: '$2=="802-11-wireless"{print $1; exit}')"
  [ -n "$con" ] && [ "$(nmcli -g 802-11-wireless.mode connection show "$con" 2>/dev/null)" = ap ] || return 0
  nmcli -g IP4.ADDRESS connection show "$con" 2>/dev/null | head -1 | cut -d/ -f1
}
running() { [ -n "$cog_pid" ] && kill -0 "$cog_pid" 2>/dev/null; }
stop()    { if running; then kill "$cog_pid" 2>/dev/null; wait "$cog_pid" 2>/dev/null; fi; cog_pid=""; }
start()   { stop; "${COG[@]}" "$1" & cog_pid=$!; }
trap 'stop; exit 0' TERM INT

# Builds the address for the clock page (WHAT=clock) or the offline screen (WHAT=offline).
address() {
  WHAT="$1" FRAME_IP="$(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | head -1)" \
  WIFI="$(wifi_name)" HOTSPOT_IP="$(hotspot_ip)" \
  PAGE="$PAGE" OFFLINE="$OFFLINE" HOTSPOT="$HOTSPOT" python3 - <<'PY'
import base64, json, os, time, urllib.parse as u
q = lambda s: u.quote(str(s), safe="")
code, pw = os.environ.get("SETUP_CODE", "").strip(), os.environ.get("CLOCK_PASSWORD", "")
try:
    look = json.loads(base64.b64decode(code).decode("utf-8")) if code else {}
except Exception:
    look = {}
if os.environ["WHAT"] == "clock":
    ip = os.environ.get("FRAME_IP") or ""
    note = "Change clock settings at:\n" + (ip + ":8080" if ip else "(not connected to Wi-Fi)")
    page = os.environ["PAGE"] + "?t=" + str(int(time.time()))   # always the newest page, never a saved copy
    try:
        ver = open("/usr/local/share/family-clock/VERSION").read().strip()
    except OSError:
        ver = ""
    extra = "&fsv=" + q(ver) + "&fsa=" + q(ip + ":8080" if ip else "")   # lets the clock page say when a software update is out
    print(page + ("#setup=" + q(code) + "&pass=" + q(pw) + "&note=" + q(note) + "&lite=1" + extra if code else ""))
else:
    keys = {k: look[k] for k in ("rotate", "layout", "fDial", "fDialX", "fDialY") if k in look}
    keys.update(wifi=os.environ.get("WIFI", ""), hotspot=os.environ["HOTSPOT"], portal=os.environ.get("HOTSPOT_IP", ""))
    print("file://" + os.environ["OFFLINE"] + "#" + "&".join(k + "=" + q(v) for k, v in keys.items()))
PY
}

mode=""; fails=0
while true; do
  if online; then
    fails=0
    if [ "$mode" != clock ] || ! running; then
      day="$(date +%F)"
      echo "Starting the clock"; start "$(address clock)"; mode=clock
    else
      if [ "$(date +%F)" != "$day" ] && [ "$(date +%-H)" -ge 4 ]; then echo "Daily refresh"; mode=""; continue; fi
    fi
    sleep 60
  else
    fails=$((fails + 1))
    if [ "$fails" -ge 3 ]; then
      # Redraw the screen when what it should say changes, e.g. once the hotspot is up and has its address
      now="$(wifi_name)|$(hotspot_ip)"
      if [ "$mode" != offline ] || ! running || [ "$now" != "$shown" ]; then
        echo "No internet: showing the Wi-Fi setup screen ($now)"; start "$(address offline)"; mode=offline; shown="$now"
      fi
    fi
    sleep 10
  fi
done
