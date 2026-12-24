#!/usr/bin/python3
"""Read Sheffield tip (HWRC) wait times from Veolia's page and send them to Home Assistant.

Run every 15 minutes by the LaunchAgent local.tip-wait-times. During opening
hours it opens the page in its own Safari window, waits for the numbers, closes
that window and POSTs the numbers to the webhook in config.json. One attempt per
run: on any failure it logs a line and exits 1. If Veolia shows a block page, it
makes no more visits until the next day.

Opening hours come from the page and are cached in state.json. To allow a single
run outside hours, create an empty file called "run-once" in this folder; the
next run deletes it. It does not override a pause after a block.
"""
import fcntl
import json
import logging
import logging.handlers
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
STATE = HERE / "state.json"
OVERRIDE = HERE / "run-once"
LOCK = HERE / ".lock"
TZ = ZoneInfo("Europe/London")
DEFAULT_HOURS = ["09:30", "15:30"]

URL = "https://www.sheffield.veolia.co.uk/hwrc-wait-times"
MARKER = "sheffield.veolia.co.uk"
SITES = {
    "beighton": "Beighton",
    "blackstock": "Blackstock",
    "shirecliffe": "Shirecliffe",
    "deepcar": "Deepcar",
    "high_green": "High Green",
}
WAIT_SECONDS = 45
PERMISSION_WAIT = 600
BLOCKED = ("you have been blocked", "verify you are human", "just a moment",
           "attention required", "checking your browser")

OPEN = """on run argv
with timeout of 600 seconds
tell application "Safari"
  set oldIds to id of every window
  make new document with properties {URL:(item 1 of argv)}
  repeat 20 times
    set newIds to id of every window
    repeat with i in newIds
      set n to i as integer
      if oldIds does not contain n then return n
    end repeat
    delay 0.25
  end repeat
  error "new Safari window not found"
end tell
end timeout
end run"""

READ = """on run argv
tell application "Safari" to return text of document of window id ((item 1 of argv) as integer)
end run"""

# Closes the window only if it is still ours: one tab, still on the Veolia site.
CLOSE = """on run argv
tell application "Safari"
  set n to (item 1 of argv) as integer
  if not (exists window id n) then return "gone"
  if (count of tabs of window id n) is not 1 then return "kept: has other tabs"
  if (URL of document of window id n) does not contain (item 2 of argv) then return "kept: different page"
  close window id n
  return "closed"
end tell
end run"""


class ReadError(Exception):
    pass


class Blocked(ReadError):
    pass


def osa(script, *args, timeout=30):
    try:
        r = subprocess.run(["/usr/bin/osascript", "-", *map(str, args)], input=script,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ReadError("Safari did not answer within %ds" % timeout) from None
    if r.returncode:
        raise ReadError("AppleScript: " + r.stderr.strip())
    return r.stdout.strip()


def parse(text):
    """Return all five sites, or None while any is missing or still loading."""
    out = {}
    for key, name in SITES.items():
        m = re.search(r"^([^\n]+)\nLocation\n%s\n(\d+)\nmin\n" % re.escape(name), text, re.M)
        if not m or m.group(1).strip().upper() == "LOADING":
            return None
        out[key] = {"minutes": int(m.group(2)), "status": m.group(1).strip()}
    return out


def parse_hours(text):
    """Return ["HH:MM", "HH:MM"] from the page, or None if not shown sensibly."""
    m = re.search(r"^[^\n]*\bHours\b[^\n]*\n(\d{1,2}:\d{2})\s*[-\u2013]\s*(\d{1,2}:\d{2})$", text, re.M)
    if not m:
        return None
    try:
        start, end = (datetime.strptime(t, "%H:%M").strftime("%H:%M") for t in m.groups())
    except ValueError:
        return None
    return [start, end] if start < end else None


def read_once():
    # Long wait: if macOS asks for permission to control Safari, the click only
    # counts while this process is still alive to receive the answer.
    window = osa(OPEN, URL, timeout=PERMISSION_WAIT)
    try:
        deadline = time.monotonic() + WAIT_SECONDS
        text = ""
        while time.monotonic() < deadline:
            time.sleep(2)
            raw = osa(READ, window)
            text = "\n".join(l.strip() for l in raw.splitlines() if l.strip())
            if any(b in text.lower() for b in BLOCKED):
                raise Blocked("BLOCKED: Veolia showed a block or challenge page")
            result = parse(text)
            if result:
                return result, parse_hours(text)
        no_data = len(re.findall(r"^NO DATA$", text, re.M))
        if no_data:
            raise ReadError("page says NO DATA for %d site(s), nothing sent" % no_data)
        raise ReadError("numbers did not appear within %ds; page showed: %r"
                        % (WAIT_SECONDS, text[:1500]))
    finally:
        try:
            state = osa(CLOSE, window, MARKER)
            if state != "closed":
                logging.warning("window %s %s", window, state)
        except ReadError as e:
            logging.warning("could not close window %s: %s", window, e)


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state) + "\n")
    tmp.replace(STATE)


def send(result):
    """POST to Home Assistant. Error text never includes the webhook address."""
    try:
        url = json.loads(CONFIG.read_text())["webhook_url"]
        req = urllib.request.Request(url, data=json.dumps(result).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        raise ReadError("Home Assistant answered HTTP %d" % e.code) from None
    except urllib.error.URLError as e:
        raise ReadError("could not reach Home Assistant: %s" % e.reason) from None
    except Exception as e:
        raise ReadError("sending failed: %s" % type(e).__name__) from None


def run():
    now = datetime.now(TZ)
    state = load_state()
    if now.date().isoformat() < state.get("paused_until", ""):
        print("paused until %s after a block page" % state["paused_until"])
        return 0
    override = OVERRIDE.exists()
    if override:
        OVERRIDE.unlink()
    start, end = state.get("hours", DEFAULT_HOURS)
    if not override and not start <= now.strftime("%H:%M") < end:
        print("outside opening hours %s-%s, nothing opened" % (start, end))
        return 0
    try:
        result, hours = read_once()
    except Blocked as e:
        state["paused_until"] = (now.date() + timedelta(days=1)).isoformat()
        save_state(state)
        logging.error("%s; no more visits until %s", e, state["paused_until"])
        return 1
    if hours:
        if hours != state.get("hours"):
            logging.info("opening hours on page: %s-%s", *hours)
            state["hours"] = hours
            save_state(state)
    else:
        logging.warning("opening hours not found on page, keeping %s-%s", start, end)
    line = json.dumps(result)
    print(line)
    status = send(result)
    logging.info("sent (HTTP %d)%s %s", status, " [run-once]" if override else "", line)
    return 0


def main():
    handler = logging.handlers.RotatingFileHandler(
        HERE / "tip_wait_times.log", maxBytes=200_000, backupCount=2)
    logging.basicConfig(handlers=[handler], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logging.warning("previous run still going, skipping")
            return 0
        try:
            return run()
        except ReadError as e:
            logging.error("%s", e)
            print(e, file=sys.stderr)
        except Exception:
            logging.exception("unexpected error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
