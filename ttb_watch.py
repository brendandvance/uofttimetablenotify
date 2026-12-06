"""
ttb_watch.py - watch UofT Timetable Builder for open seats in specific sections
and send a push notification to your phone when one opens up.

Default target: GGR124H1 S, TUT0101 and TUT0102 (Thursday 10-11).

Setup (one time):
    pip install playwright certifi
    python -m playwright install chromium

Phone alerts use ntfy (free, no account):
    1. Install the "ntfy" app (iOS App Store / Google Play).
    2. In the app tap + and subscribe to the topic in NTFY_TOPIC below
       (server: ntfy.sh). Anyone who knows the topic name can read it,
       so keep it private.

Run:
    python ttb_watch.py              # checks now, then every hour, forever
    python ttb_watch.py --once       # single check (for cron / Task Scheduler)
    python ttb_watch.py --test       # sends a test notification and exits

You get one notification when a watched section goes from full to open (not every
hour while it stays open). State is kept in ttb_watch_state.json next to the
script.
"""

import argparse
import json
import os
import ssl
import urllib.request
import re
import sys
import time
from datetime import datetime
from pathlib import Path

COURSE = "GGR124"                  # what to type in the search box
COURSE_HEADER = "GGR124H1 S"       # the result row to expand (S = winter)
WATCH = ["TUT0101", "TUT0102"]     # sections to watch
INTERVAL_SECONDS = 60 * 60         # one hour
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "ggr124-brendan-90548f90")  # subscribe to this in the ntfy app

TTB_URL = "https://ttb.utoronto.ca/"
STATE_FILE = Path(__file__).with_name("ttb_watch_state.json")


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def parse_sections(text):
    """Return {section: (open_seats, capacity, day_time)} from TTB course text."""
    out = {}
    pattern = re.compile(
        r"\b((?:LEC|TUT|PRA)\d{4})\b"           # section code
        r"(?:(?!\b(?:LEC|TUT|PRA)\d{4}\b).)*?"   # stay inside this section
        r"Availability\s*(\d+)\s*of\s*(\d+)",
        re.S,
    )
    for m in pattern.finditer(text):
        block = m.group(0)
        dt = re.search(
            r"((?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day[^\n]*?\d{1,2}:\d{2}\s*[AP]M\s*-\s*\d{1,2}:\d{2}\s*[AP]M)",
            block,
        )
        out[m.group(1)] = (int(m.group(2)), int(m.group(3)), dt.group(1) if dt else "")
    return out


def fetch_sections():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(TTB_URL, wait_until="networkidle", timeout=60000)

        page.get_by_role("combobox", name="Faculty / Division (Required)").click()
        opts = page.get_by_role("checkbox", name="Faculty of Arts and Science", exact=True)
        opts.first.wait_for(state="attached", timeout=10000)
        for i in range(opts.count()):
            if opts.nth(i).is_visible():
                opts.nth(i).click()
                break
        else:
            page.get_by_text("Faculty of Arts and Science", exact=True).first.click()
        page.keyboard.press("Escape")

        box = page.get_by_role("combobox", name="Course Code, Course Title, or Keyword")
        box.click()
        box.fill(COURSE)
        page.wait_for_timeout(1500)
        page.keyboard.press("Escape")  # close the autocomplete list

        search = page.get_by_role("button", name="Search", exact=True)
        header = page.get_by_role("button", name=re.compile("^" + re.escape(COURSE_HEADER)))
        for _ in range(3):  # first click sometimes only closes the suggestions
            search.click()
            try:
                header.first.wait_for(timeout=10000)
                break
            except Exception:
                continue
        else:
            raise RuntimeError(f"Could not find {COURSE_HEADER} in search results")

        header.first.click()
        page.get_by_text("Availability").first.wait_for(timeout=15000)
        page.wait_for_timeout(1000)
        text = page.locator("main").inner_text()
        browser.close()

    # keep only the text for this course
    start = text.find(COURSE_HEADER)
    text = text[start:] if start >= 0 else text
    sections = parse_sections(text)
    if not sections:
        raise RuntimeError("Page loaded but no sections were parsed")
    return sections


def notify(title, body, urgent=True):
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=body.encode("utf-8"),
        method="POST",
        headers={
            "Title": title,
            "Priority": "urgent" if urgent else "default",
            "Tags": "rotating_light" if urgent else "warning",
            "Click": "https://acorn.utoronto.ca",
        },
    )
    try:
        import certifi  # up-to-date trusted certificates (pip install certifi)
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
        r.read()
    log(f"Notification sent: {title}")


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def check_once():
    sections = fetch_sections()
    state = load_state()
    newly_open = []
    for sec in WATCH:
        if sec not in sections:
            log(f"{sec}: not found on page")
            continue
        open_seats, cap, dt = sections[sec]
        log(f"{COURSE_HEADER} {sec} ({dt}): {open_seats} of {cap} open")
        was_open = state.get(sec, 0) > 0
        if open_seats > 0 and not was_open:
            newly_open.append((sec, open_seats, cap, dt))
        state[sec] = open_seats
    STATE_FILE.write_text(json.dumps(state))

    if newly_open:
        lines = [f"{s}  {dt}  -  {o} of {c} seats open" for s, o, c, dt in newly_open]
        notify(
            f"Seat open: {COURSE_HEADER} " + ", ".join(s for s, *_ in newly_open),
            "\n".join(lines) + "\nTap to open ACORN and enrol now.",
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="check once and exit")
    ap.add_argument("--test", action="store_true", help="send a test notification and exit")
    args = ap.parse_args()

    if args.test:
        notify("ttb_watch test", "Phone alerts are working.", urgent=False)
        return

    failures = 0
    while True:
        try:
            check_once()
            failures = 0
        except Exception as e:
            failures += 1
            log(f"Check failed ({failures} in a row): {e}")
            if failures == 3:
                try:
                    notify("ttb_watch is failing", f"Last error: {e}", urgent=False)
                except Exception as e2:
                    log(f"Could not send failure notification: {e2}")
        if args.once:
            sys.exit(1 if failures else 0)
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
