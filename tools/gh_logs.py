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
GONE = re.compile(r"HTTP 40[49]|HTTP 410|Not Found|Gone|expired", re.I)


class LogError(RuntimeError):
    pass


def _gh(args):
    return subprocess.run(["gh", "api", *args], capture_output=True, text=True)


def job_log(repo, job_id, tries=3, wait=2.0, run=_gh):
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
        if GONE.search(err):
            return None
        if TRANSIENT.search(err) and attempt < tries - 1:
            time.sleep(wait * 2 ** attempt)
            continue
        break
    raise LogError(f"gh api {path}: {(r.stderr or '').strip()[:300]}")
