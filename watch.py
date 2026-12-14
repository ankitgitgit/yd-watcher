"""
YourDOST slot watcher (alert only, never books).

Logs in with your own account, opens the reschedule page for each upcoming
session with your expert, and sends a phone notification (ntfy) whenever the
page no longer says "No Upcoming Slots".

Environment variables:
  YD_EMAIL, YD_PASSWORD   your YourDOST login
  NTFY_TOPIC              your private ntfy topic name (keep it secret)
  YD_LOGIN_URL            optional, defaults to https://yourdost.com/onboarding
  STATE_FILE              optional, defaults to state.json next to this file

Usage:
  python watch.py            run one check
  python watch.py --test     send a test notification and exit
"""

import hashlib
import json
import os
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import sync_playwright

BASE = "https://yourdost.com"
DASHBOARD = BASE + "/userDashboard/home"
LOGIN_URL = os.environ.get("YD_LOGIN_URL", BASE + "/onboarding")
STATE_FILE = os.environ.get(
    "STATE_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
)
NO_SLOTS_TEXT = "No Upcoming Slots"


def notify(title, message, click=None, priority="high"):
    topic = os.environ["NTFY_TOPIC"]
    headers = {"Title": title, "Priority": priority, "Tags": "calendar"}
    if click:
        headers["Click"] = click
    resp = requests.post(
        "https://ntfy.sh/" + topic,
        data=message.encode("utf-8"),
        headers=headers,
        timeout=20,
    )
    resp.raise_for_status()


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def today_ist():
    return datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()


def send_daily_heartbeat(state, message):
    """One low-priority ping per IST day, so silence means the watcher is dead."""
    if state.get("last_heartbeat_date") == today_ist():
        return False
    notify("YD watcher is running", message, priority="default")
    state["last_heartbeat_date"] = today_ist()
    print("Daily heartbeat sent.")
    return True


def login(page):
    # YourDOST login is two steps on one page: enter email, press Continue,
    # then the password box appears and you press Continue again.
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
    page.get_by_placeholder("Email, Phone or Username").fill(os.environ["YD_EMAIL"])
    page.get_by_role("button", name="Continue").click()
    page.wait_for_selector("input[type=password]", timeout=30000)
    page.fill("input[type=password]", os.environ["YD_PASSWORD"])
    page.get_by_role("button", name="Continue").click()
    page.wait_for_load_state("networkidle")


def check_reschedule_pages(page):
    """Return a list of (url, body_text, has_slots) for each upcoming session."""
    page.goto(DASHBOARD, wait_until="domcontentloaded")
    page.wait_for_load_state("networkidle")
    if "onboarding" in page.url.lower() or "login" in page.url.lower():
        raise RuntimeError("not logged in: login failed (check credentials)")
    buttons = page.get_by_role("button", name=re.compile("RESCHEDULE", re.I))
    results = []
    for i in range(buttons.count()):
        page.goto(DASHBOARD, wait_until="domcontentloaded")
        page.wait_for_load_state("networkidle")
        page.get_by_role("button", name=re.compile("RESCHEDULE", re.I)).nth(i).click()
        page.wait_for_load_state("networkidle")
        body = page.inner_text("body")
        results.append((page.url, body, NO_SLOTS_TEXT not in body))
    return results


def run_check():
    state = load_state()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            login(page)
            results = check_reschedule_pages(page)
        except Exception as e:
            browser.close()
            notify(
                "YourDOST watcher: check failed",
                "Could not finish the check: %s. Login or page may have changed." % e,
                priority="default",
            )
            raise
        browser.close()

    open_results = [r for r in results if r[2]]
    if not open_results:
        state.pop("last_fingerprint", None)
        send_daily_heartbeat(
            state,
            "No open slots. Checked %d session(s). "
            "This once-a-day message means the watcher is alive." % len(results),
        )
        save_state(state)
        print("No slots open. Checked %d session(s)." % len(results))
        return

    url, body, _ = open_results[0]
    fingerprint = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if fingerprint == state.get("last_fingerprint"):
        send_daily_heartbeat(
            state,
            "A slot is still showing as open (you were already alerted). "
            "This once-a-day message means the watcher is alive.",
        )
        save_state(state)
        print("Slots still showing as open, already notified. Not sending again.")
        return

    notify(
        "Ananya may have an open slot",
        "The reschedule page no longer says 'No Upcoming Slots'. "
        "Open it now and pick a time. The watcher did not book anything.",
        click=url,
    )
    state["last_fingerprint"] = fingerprint
    state["last_heartbeat_date"] = today_ist()
    save_state(state)
    print("Notification sent.")


if __name__ == "__main__":
    if "--test" in sys.argv:
        notify("YourDOST watcher test", "If you see this, notifications work.", priority="default")
        print("Test notification sent.")
    else:
        run_check()
