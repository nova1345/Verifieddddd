"""Roblox Verified Wave Watcher (server version, for GitHub Actions).

Polls Roblox every POLL_SECONDS. Each time a watched user newly gets the
verified badge, spams @everyone pings to the Discord webhook and records them
in state.json (committed back to the repo so later runs don't re-alert).
Keeps watching for the rest of the batch. When every watched user is verified,
exits with code 10 so the workflow turns itself off.

Exit codes: 0 = run time limit reached (workflow starts next run), 10 = all
verified (workflow turns off), anything else = error.

Env:
  USERNAMES        comma-separated Roblox usernames
  DISCORD_WEBHOOK  Discord webhook URL (secret)
  POLL_SECONDS     default 15
  RUN_SECONDS      default 20400 (5h40m, under the 6h job limit)
  PING_COUNT       default 15
  TEST_PING        "true" = send one test message (no @everyone) and exit
  STATE_FILE       default state.json
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

USERNAMES = [u.strip() for u in os.environ.get("USERNAMES", "").split(",") if u.strip()]
WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
POLL = int(os.environ.get("POLL_SECONDS", "15"))
RUN = int(os.environ.get("RUN_SECONDS", "20400"))
PINGS = int(os.environ.get("PING_COUNT", "15"))
TEST = os.environ.get("TEST_PING", "").lower() == "true"
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
FAIL_WARN_AFTER = 20  # consecutive Roblox failures before a Discord warning (~5 min)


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
        return False
    payload = {
        "content": content,
        "allowed_mentions": {"parse": ["everyone"] if ping_everyone else []},
    }
    for _ in range(4):
        try:
            status, _ = post_json(WEBHOOK, payload)
            log(f"Discord: {status}")
            return True
        except urllib.error.HTTPError as e:
            log(f"Discord HTTP {e.code}")
            time.sleep(3 if e.code == 429 else 1)
        except Exception as e:  # network error
            log(f"Discord error: {e}")
            time.sleep(2)
    return False


def load_alerted():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return {n.lower() for n in json.load(f).get("alerted", [])}
    except FileNotFoundError:
        return set()
    except Exception as e:
        log(f"state file unreadable ({e}), starting empty")
        return set()


def save_alerted(alerted):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"alerted": sorted(alerted)}, f, indent=2)
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    cmds = [
        ["git", "config", "user.name", "verified-wave-watcher"],
        ["git", "config", "user.email", "actions@users.noreply.github.com"],
        ["git", "add", STATE_FILE],
        ["git", "commit", "-m", "Update alerted users"],
        ["git", "pull", "--rebase"],
        ["git", "push"],
    ]
    for c in cmds:
        r = subprocess.run(c, capture_output=True, text=True)
        if r.returncode != 0:
            log(f"git step failed: {' '.join(c)}: {r.stderr.strip()[:200]}")
            return


def main():
    if not USERNAMES:
        log("USERNAMES is empty")
        return 1

    if TEST:
        discord("Test from Verified Wave Watcher (GitHub Actions). Webhook works.", False)
        return 0

    watched = {n.lower() for n in USERNAMES}
    alerted = load_alerted() & watched
    log(f"Watching {', '.join(USERNAMES)} every {POLL}s for up to {RUN}s")
    if alerted:
        log(f"Already alerted earlier: {', '.join(sorted(alerted))}")
    if watched <= alerted:
        log("Everyone already alerted, nothing left to watch")
        return 10

    end = time.time() + RUN
    first = True
    fails = 0
    warned = False
    while time.time() < end:
        try:
            status = fetch_status()
            fails = 0
            if warned:
                discord("Watcher recovered: Roblox API reachable again.", False)
                warned = False
        except Exception as e:
            fails += 1
            log(f"Roblox fetch failed ({fails}): {e}")
            if fails >= FAIL_WARN_AFTER and not warned:
                discord(f"Watcher warning: Roblox API failing for ~{fails * POLL // 60} min. Still retrying.", False)
                warned = True
            time.sleep(POLL)
            continue

        if first:
            found = {k.lower() for k in status}
            lines = []
            for n in USERNAMES:
                match = next((k for k in status if k.lower() == n.lower()), None)
                s = "NOT FOUND, check spelling" if match is None else ("VERIFIED" if status[match] else "not verified")
                lines.append(f"{n}: {s}")
                log(f"  {n}: {s}")
            missing = [n for n in USERNAMES if n.lower() not in found]
            note = f"\nNot found on Roblox: {', '.join(missing)}" if missing else ""
            discord("Watcher online, checking every %ss.\n%s%s" % (POLL, "\n".join(lines), note), False)
            first = False

        verified_now = {name.lower(): name for name, v in status.items() if v}
        new = [verified_now[k] for k in verified_now if k not in alerted]
        if new:
            if not alerted:
                headline = "ROBLOX VERIFIED WAVE STARTED!"
            else:
                headline = "MORE VERIFIED IN THE WAVE!"
            still = [n for n in USERNAMES if n.lower() not in verified_now]
            msg = f"@everyone {headline} Newly verified: {', '.join(new)}"
            if still:
                msg += f" | Not yet: {', '.join(still)}"
            log(msg)
            for i in range(1, PINGS + 1):
                discord(f"{msg} ({i}/{PINGS})", True)
                time.sleep(1.2)  # stay under Discord webhook rate limit
            alerted |= {n.lower() for n in new}
            save_alerted(alerted)
            if watched <= alerted:
                discord("All watched users are verified. Watcher turning off.", False)
                return 10
        else:
            log("no change")
        time.sleep(POLL)

    log("Run time limit reached, next run continues watching")
    return 0


if __name__ == "__main__":
    sys.exit(main())
