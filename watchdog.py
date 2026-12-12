#!/usr/bin/env python3
"""Watchdog for the GA6 chart watcher.

Runs every 30 minutes. If the watcher has not published a status update for
more than 35 minutes (i.e. no job is actually polling), it dispatches a fresh
watch run. Also stops once a full mark is recorded or the GA6 window closes.

Safe to run repeatedly: the watcher's `concurrency` group keeps at most one
job running, so an extra dispatch can only create a pending hand-off run.
"""
import calendar, json, os, subprocess, sys, time, urllib.request

REPO = os.environ.get("REPO") or os.environ.get("GITHUB_REPOSITORY", "")
STALE_SECONDS = int(os.environ.get("STALE_SECONDS", "2100"))  # 35 min
# GA6 closes 2026-12-20 23:59:59 IST == 2026-12-20T18:29:59Z
CLOSES_UTC = calendar.timegm((2026, 12, 20, 18, 29, 59, 0, 0, 0))
DRY = os.environ.get("DRY_RUN") == "1"
STATUS_URL = os.environ.get("STATUS_URL", "")


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def read_status():
    url = STATUS_URL or f"https://raw.githubusercontent.com/{REPO}/main/status.json"
    if not url.startswith("file:"):
        url += ("&" if "?" in url else "?") + f"x={int(time.time())}"
    with urllib.request.urlopen(url, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def main():
    if not REPO:
        sys.exit("REPO / GITHUB_REPOSITORY is not set")
    now = time.time()
    if now > CLOSES_UTC:
        log("GA6 window has closed; watchdog idle")
        return
    try:
        s = read_status()
        updated = s.get("updated") or ""
        ts = calendar.timegm(time.strptime(updated, "%Y-%m-%dT%H:%M:%SZ"))
        age = now - ts
        score = s.get("score") or 0
        log(f"status age {int(age)}s, score {score}, note {s.get('note', '')!r}")
    except Exception as e:  # missing/unreadable status counts as stale
        age, score = 10 ** 9, 0
        log("could not read status:", type(e).__name__, str(e)[:160])
    if score >= 1:
        log("full mark already recorded; watchdog idle")
        return
    if age < STALE_SECONDS:
        log("watcher healthy; nothing to do")
        return
    if DRY:
        log(f"stale (> {STALE_SECONDS}s) -> would dispatch watch.yml")
        return
    log("watcher looks down -> dispatching watch.yml")
    subprocess.run(["gh", "api", "-X", "POST",
                    f"repos/{REPO}/actions/workflows/watch.yml/dispatches",
                    "-f", "ref=main"], check=True)
    log("dispatch requested")


if __name__ == "__main__":
    main()
