"""Roblox Verified Wave Watcher (server version, for GitHub Actions).

Polls Roblox every POLL_SECONDS. If ANY watched user has the verified badge,
spams @everyone pings to the Discord webhook, then exits with code 10 so the
workflow can disable itself. Runs for at most RUN_SECONDS, then exits 0 so the
next scheduled run takes over.

Env:
  USERNAMES        comma-separated Roblox usernames
  DISCORD_WEBHOOK  Discord webhook URL (secret)
  POLL_SECONDS     default 20
  RUN_SECONDS      default 20400 (5h40m, under the 6h job limit)
  PING_COUNT       default 15
  TEST_PING        "true" = send one test message (no @everyone) and exit
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

USERNAMES = [u.strip() for u in os.environ.get("USERNAMES", "").split(",") if u.strip()]
WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
POLL = int(os.environ.get("POLL_SECONDS", "20"))
RUN = int(os.environ.get("RUN_SECONDS", "20400"))
PINGS = int(os.environ.get("PING_COUNT", "15"))
TEST = os.environ.get("TEST_PING", "").lower() == "true"


def log(msg):
    print(f"{time.strftime('%H:%M:%S', time.gmtime())} {msg}", flush=True)


def post_json(url, payload, timeout=15):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "verified-wave-watcher"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return r.status, (json.loads(body) if body else None)


def fetch_status():
    _, data = post_json(
        "https://users.roblox.com/v1/usernames/users",
        {"usernames": USERNAMES, "excludeBannedUsers": False},
    )
    return {u["name"]: bool(u.get("hasVerifiedBadge")) for u in data.get("data", [])}


def discord(content, ping_everyone):
    if not WEBHOOK:
        log("No DISCORD_WEBHOOK set, skipping Discord message")
        return
    payload = {
        "content": content,
        "allowed_mentions": {"parse": ["everyone"] if ping_everyone else []},
    }
    for attempt in range(3):
        try:
            status, _ = post_json(WEBHOOK, payload)
            log(f"Discord: {status}")
            return
        except urllib.error.HTTPError as e:
            log(f"Discord HTTP {e.code}")
            time.sleep(3 if e.code == 429 else 1)
        except Exception as e:  # network error
            log(f"Discord error: {e}")
            time.sleep(2)


def main():
    if not USERNAMES:
        log("USERNAMES is empty")
        return 1

    if TEST:
        discord("Test from Verified Wave Watcher (GitHub Actions). Webhook works.", False)
        return 0

    log(f"Watching {', '.join(USERNAMES)} every {POLL}s for up to {RUN}s")
    end = time.time() + RUN
    first = True
    while time.time() < end:
        try:
            status = fetch_status()
        except Exception as e:
            log(f"Roblox fetch failed: {e}")
            time.sleep(POLL)
            continue

        if first:
            for n in USERNAMES:
                match = next((k for k in status if k.lower() == n.lower()), None)
                log(f"  {n}: " + ("NOT FOUND, check spelling" if match is None else f"verified={status[match]}"))
            first = False

        verified = [name for name, v in status.items() if v]
        if verified:
            msg = f"@everyone ROBLOX VERIFIED WAVE STARTED! Now verified: {', '.join(verified)}"
            log(msg)
            for i in range(1, PINGS + 1):
                discord(f"{msg} ({i}/{PINGS})", True)
                time.sleep(1.2)  # stay under Discord webhook rate limit
            return 10

        log("no change")
        time.sleep(POLL)

    log("Run time limit reached, next scheduled run continues watching")
    return 0


if __name__ == "__main__":
    sys.exit(main())
