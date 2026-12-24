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

online()  { curl -s --head --max-time 10 "$PAGE" >/dev/null; }
running() { [ -n "$cog_pid" ] && kill -0 "$cog_pid" 2>/dev/null; }
stop()    { if running; then kill "$cog_pid" 2>/dev/null; wait "$cog_pid" 2>/dev/null; fi; cog_pid=""; }
start()   { stop; "${COG[@]}" "$1" & cog_pid=$!; }
trap 'stop; exit 0' TERM INT

# Builds the address for the clock page (WHAT=clock) or the offline screen (WHAT=offline).
address() {
  WHAT="$1" FRAME_IP="$(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | head -1)" \
  WIFI="$(nmcli -t -f active,ssid dev wifi 2>/dev/null | awk -F: '$1=="yes"{print $2; exit}')" \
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
    keys.update(wifi=os.environ.get("WIFI", ""), hotspot=os.environ["HOTSPOT"])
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
    if [ "$fails" -ge 3 ] && { [ "$mode" != offline ] || ! running; }; then
      echo "No internet: showing the Wi-Fi setup screen"; start "$(address offline)"; mode=offline
    fi
    sleep 10
  fi
done
