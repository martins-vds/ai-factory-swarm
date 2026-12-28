"""Read a GitHub Actions job's log with `gh api`, whatever the gh version (M7).

gh 2.108 refuses to print a response that contains terminal escape sequences unless it's given
`--allow-escape-sequences`. A job log with ANSI colour (nearly every `run:` step) then made `gh api …/logs` exit 1,
and the callers took the failure for an expired log: harness_coverage found no `AFS-TOOL` marks in any such job
(fog_rewalk.py "passed 0, failed 0" after it ran), and afs-flaky lost the failing test ids. Older gh versions
don't know the flag, so it's added only when the refusal says to.

`job_log(repo, job_id)` returns the text, or None when GitHub no longer has the log (404/410, logs expire).
Any other failure raises LogError, so a broken read can't pass for missing evidence.
"""
import re
import subprocess
import time

ESCAPES = "--allow-escape-sequences"
TRANSIENT = re.compile(r"HTTP 5\d\d|timed? ?out|connection reset|EOF", re.I)
GONE = re.compile(r"HTTP 404|HTTP 410|Not Found|Gone|expired", re.I)
# GitHub's primary, secondary and concurrency limits: a 403 or 429 that says "rate limit" (M7: two coverage runs at
# once got 403 on actions/runs with the core quota at 4950/5000, and both lost an hour of reading). Wait, don't fail.
RATE_LIMITED = re.compile(r"rate limit|HTTP 429|abuse detection|retry later", re.I)


def rate_wait(attempt, base=60.0, cap=600.0, reset=None, now=None):
    """Seconds to wait after the attempt-th rate-limited answer: 1, 2, 4, 8 minutes, then 10; or until the core
    quota resets (`reset`, epoch seconds from `rate_limit`) when that's later, at most an hour (WSL on #465: an
    exhausted quota stayed blocked 35 minutes, past the ladder)."""
    ladder = min(cap, base * 2 ** attempt)
    if reset is None:
        return ladder
    import time as _time
    until = float(reset) - (now if now is not None else _time.time()) + 5
    return max(ladder, min(until, 3600.0))


def quota_reset(run=None):
    """Epoch seconds when the exhausted core quota resets, or None (quota left, or unreadable)."""
    import json
    try:     # best effort: the wait ladder still applies when the quota can't be read
        r = (run or (lambda args: subprocess.run(["gh", "api", *args], capture_output=True, text=True)))(["rate_limit"])
        core = json.loads(r.stdout or "{}")["resources"]["core"]
    except Exception:  # noqa: BLE001
        return None
    return core.get("reset") if core.get("remaining", 1) == 0 else None


class LogError(RuntimeError):
    pass


def _gh(args):
    return subprocess.run(["gh", "api", *args], capture_output=True, text=True)


def job_log(repo, job_id, tries=5, wait=2.0, run=_gh):
    path = f"repos/{repo}/actions/jobs/{job_id}/logs"
    flags = []
    r = None
    for attempt in range(tries):
        r = run([*flags, path])
        if r.returncode == 0:
            return r.stdout
        err = (r.stderr or "").strip()
        if ESCAPES in err and not flags:            # this gh refuses the colours: ask it to print them
            flags = [ESCAPES]
            continue
        if flags and "unknown flag" in err:          # an older gh: the refusal can't have come from it
            flags = []
            continue
        if RATE_LIMITED.search(err) and attempt < tries - 1:
            time.sleep(rate_wait(attempt, base=wait * 30))
            continue
        if GONE.search(err):
            return None
        if TRANSIENT.search(err) and attempt < tries - 1:
            time.sleep(wait * 2 ** attempt)
            continue
        break
    raise LogError(f"gh api {path}: {(r.stderr or '').strip()[:300]}")
