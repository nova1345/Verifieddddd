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
import urllib.parse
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


def name_status(name):
    """Early warning: Roblox blocks a soon-to-be-verified user's name as a
    display name (~1h before the badge). Returns available/blocked/unknown."""
    url = ("https://users.roblox.com/v1/display-names/validate?displayName="
           + urllib.parse.quote(name) + "&birthdate=2000-01-01")
    req = urllib.request.Request(url, headers={"User-Agent": "verified-wave-watcher"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return "available" if r.status == 200 else "unknown"
    except urllib.error.HTTPError as e:
        if e.code == 400:
            try:
                errs = json.loads(e.read()).get("errors", [])
                if any(err.get("code") == 9 for err in errs):
                    return "blocked"
            except Exception:
                pass
        return "unknown"
    except Exception:
        return "unknown"


def spam(msg):
    log(msg)
    for i in range(1, PINGS + 1):
        discord(f"@everyone {msg} ({i}/{PINGS})", True)
        time.sleep(1.2)  # stay under Discord webhook rate limit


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


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return ({n.lower() for n in d.get("alerted", [])},
                {n.lower() for n in d.get("early_alerted", [])})
    except FileNotFoundError:
        return set(), set()
    except Exception as e:
        log(f"state file unreadable ({e}), starting empty")
        return set(), set()


def save_state(alerted, early):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"alerted": sorted(alerted), "early_alerted": sorted(early)}, f, indent=2)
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
    alerted, early = load_state()
    alerted &= watched
    early &= watched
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

        verified_now = {name.lower(): name for name, v in status.items() if v}

        # Early warning: name blocked as display name, badge not there yet
        names = {}
        for n in USERNAMES:
            if n.lower() in verified_now or n.lower() in early:
                continue
            names[n] = name_status(n)
            time.sleep(0.3)

        if first:
            found = {k.lower() for k in status}
            lines = []
            for n in USERNAMES:
                match = next((k for k in status if k.lower() == n.lower()), None)
                if match is None:
                    s = "NOT FOUND, check spelling"
                elif status[match]:
                    s = "VERIFIED"
                else:
                    s = f"not verified, name {names.get(n, 'already flagged')}"
                lines.append(f"{n}: {s}")
                log(f"  {n}: {s}")
            missing = [n for n in USERNAMES if n.lower() not in found]
            note = f"\nNot found on Roblox: {', '.join(missing)}" if missing else ""
            discord("Watcher online, checking every %ss.\n%s%s" % (POLL, "\n".join(lines), note), False)
            first = False

        changed = False
        blocked = [n for n, s in names.items() if s == "blocked"]
        if blocked:
            spam(f"EARLY WARNING: Roblox blocked the name of {', '.join(blocked)}. "
                 f"Verified wave likely within ~1 hour!")
            early |= {n.lower() for n in blocked}
            changed = True

        new = [verified_now[k] for k in verified_now if k not in alerted]
        if new:
            headline = "ROBLOX VERIFIED WAVE STARTED!" if not alerted else "MORE VERIFIED IN THE WAVE!"
            still = [n for n in USERNAMES if n.lower() not in verified_now]
            msg = f"{headline} Newly verified: {', '.join(new)}"
            if still:
                msg += f" | Not yet: {', '.join(still)}"
            spam(msg)
            alerted |= {n.lower() for n in new}
            changed = True

        if changed:
            save_state(alerted, early)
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
