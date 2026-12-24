"""Run a harness tool under the session's pinned Python, whichever `python` started it (M7).

The session's setup puts the pinned venv first on the PATH and exports VIRTUAL_ENV (afs-session-setup's `python`
step). But the sub-agents the Program Orchestrator dispatches don't inherit that environment: on the .NET stand-in
an Auditor built its own Graphify venv, put its `bin` first, and ran `python .migration/harness/tools/afs-understand`
under Graphify's interpreter, which has no jsonschema. Every "No module named 'yaml'" that day had the same cause.

So a tool doesn't trust the caller's interpreter. It calls `ensure()` before its third-party imports. If this
Python lacks them, the tool runs itself again under the first pinned venv it finds: $AFS_PYTHON, $VIRTUAL_ENV,
`.afs-local/venv` in the current folder or above (a local session, afs-orchestrate), then `~/.afs/venv` (a cloud
session). Found on disk, not in the environment, so it works however the tool was started. If none has them, it
says so instead of failing with an import error.
"""
import importlib.util
import os
import pathlib
import sys

NEEDED = ("yaml", "jsonschema")
REEXEC = "AFS_PYTHON_REEXEC"


def candidates(cwd=None):
    if os.environ.get("AFS_PYTHON"):
        yield pathlib.Path(os.environ["AFS_PYTHON"])
    if os.environ.get("VIRTUAL_ENV"):
        yield pathlib.Path(os.environ["VIRTUAL_ENV"]) / "bin/python"
    here = pathlib.Path(cwd or os.getcwd()).resolve()
    for d in (here, *here.parents):
        yield d / ".afs-local/venv/bin/python"
    yield pathlib.Path.home() / ".afs/venv/bin/python"


def is_running(candidate):
    """Whether `candidate` is the interpreter running now. A venv's `bin/python` is usually a symlink to the base
    interpreter (uv, and the stdlib `venv` on Linux); what makes it the venv is the `pyvenv.cfg` beside it, so it
    must be compared as a venv, by its folder against `sys.prefix`, never by its resolved path. Comparing resolved
    paths skipped the pinned venv whenever the bare `python` was its base interpreter (M7: the Auditor, still)."""
    if os.path.abspath(candidate) == os.path.abspath(sys.executable):
        return True
    venv = pathlib.Path(candidate).parent.parent
    if (venv / "pyvenv.cfg").is_file():
        return venv.resolve() == pathlib.Path(sys.prefix).resolve()
    return pathlib.Path(candidate).resolve() == pathlib.Path(sys.executable).resolve()


def ensure(*modules):
    modules = modules or NEEDED
    missing = [m for m in modules if importlib.util.find_spec(m) is None]
    if not missing:
        return
    tool = pathlib.Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "harness tool"
    if os.environ.get(REEXEC):           # already re-run once: don't loop
        raise SystemExit(f"{tool}: the pinned Python ({sys.executable}) has no {', '.join(missing)}; rerun "
                         "afs-session-setup's `python` step")
    for c in candidates():
        if c.is_file() and not is_running(c):
            os.environ[REEXEC] = "1"
            os.execv(str(c), [str(c), *sys.argv])
    raise SystemExit(f"{tool}: this Python ({sys.executable}) has no {', '.join(missing)}, and no pinned venv was "
                     "found ($AFS_PYTHON, $VIRTUAL_ENV, .afs-local/venv, ~/.afs/venv): run afs-session-setup's "
                     "`python` step, or start the session with afs-orchestrate")
