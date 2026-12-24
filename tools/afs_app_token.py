"""An installation token from the AFS GitHub App for one repository, minted on the operator's machine (M7).

The workflows already open their PRs with the App's token (ADR-0098). A local Program Orchestrator opened its PRs
under the operator's own login, and GitHub refuses an approving review from a PR's author. So when the approver is
the operator, the slice's sign-off (check_signoff.py) could never be given on a PR the orchestrator opened.
afs-gh opens PRs with this token instead.

  mint(client_id, key_file, repo) -> token

The JWT is signed RS256 with `openssl` (no extra Python packages). The private key is the operator's own file,
named by AFS_APP_PRIVATE_KEY_FILE: nothing here asks for it, copies it or writes it anywhere. A minted token is
cached beside the session's tools (`.afs-local/app-token.json`, git-excluded) until five minutes before it expires.
"""
import base64
import json
import os
import pathlib
import subprocess
import time
import urllib.request

API = "https://api.github.com"


class AppTokenError(Exception):
    pass


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt(client_id, key_file, now=None):
    now = int(now or time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": client_id}).encode())
    signing = f"{head}.{body}".encode()
    r = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key_file)], input=signing, capture_output=True)
    if r.returncode:
        raise AppTokenError(f"openssl couldn't sign with {key_file}: {r.stderr.decode().strip()}")
    return f"{head}.{body}.{_b64(r.stdout)}"


def _call(method, path, token):
    req = urllib.request.Request(API + path, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise AppTokenError(f"{method} {path}: HTTP {e.code} {e.read().decode(errors='replace')[:200]}") from e


def mint(client_id, key_file, repo, cache=None):
    return mint_with_permissions(client_id, key_file, repo, cache)[0]


def mint_with_permissions(client_id, key_file, repo, cache=None):
    """(token, the installation's permissions on the repository, e.g. {"issues": "write"})."""
    cache = pathlib.Path(cache) if cache else None
    if cache and cache.is_file():
        try:
            c = json.loads(cache.read_text(encoding="utf-8"))
            if c.get("repo") == repo and c.get("expires_epoch", 0) - 300 > time.time():
                return c["token"], c.get("permissions") or {}
        except (ValueError, KeyError):
            pass
    j = jwt(client_id, key_file)
    inst = _call("GET", f"/repos/{repo}/installation", j)
    got = _call("POST", f"/app/installations/{inst['id']}/access_tokens", j)
    token = got["token"]
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        expires = time.mktime(time.strptime(got["expires_at"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        cache.write_text(json.dumps({"repo": repo, "token": token, "expires_epoch": expires,
                                     "permissions": got.get("permissions") or {}}), encoding="utf-8")
        os.chmod(cache, 0o600)
    return token, got.get("permissions") or {}
