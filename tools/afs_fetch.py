"""Shallow-fetch one pinned commit from GitHub, with a time limit and retries.

CI's "Pinned upstream" job failed at random: a single `git fetch --depth 1` of a pinned commit hung for minutes,
then exited 128 (swarm #266, #271, #273). A pinned commit doesn't change, so trying again is safe. Each attempt
gets `timeout` seconds; a failed or timed-out attempt is retried after a short backoff, and the last error is
raised once `attempts` are used up. Standard library only; used by bootstrap.py, check_lock.py and vendor_skills.py.
"""
import subprocess
import time

ATTEMPTS = 3
TIMEOUT = 180
BACKOFF = (5, 20)


def shallow_fetch(directory, repo, commit, *extra, attempts=ATTEMPTS, timeout=TIMEOUT, sleep=time.sleep,
                  run=subprocess.run):
    """`git -C directory fetch -q --depth 1 [extra] https://github.com/<repo> <commit>`, retried."""
    cmd = ["git", "-C", str(directory), "fetch", "-q", "--depth", "1", *extra, f"https://github.com/{repo}", commit]
    last = None
    for attempt in range(attempts):
        try:
            return run(cmd, check=True, capture_output=True, text=True, timeout=timeout)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            last = exc
            if attempt < attempts - 1:
                sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    raise last
