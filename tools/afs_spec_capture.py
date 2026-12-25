"""Captures in spec cases: a value the target generates, used later in the same case (ADR-0105 amendment, M7).

A setup request (`given.requests`) may name values from its answer:

  capture: {id: id, created: createdDate, location: headers.location}

and anything after it in the case, later setup requests, `when` and `then`, refers to them as `${id}`. In `then`,
`${response.<path>}` is the same path read from the case's own answer, so a 201's `Location` can be checked against
the id it returned: `headers: {Location: "/api/books/${response.id}"}`.

A path is `headers.<name>` (case-insensitive) or a dotted path into the JSON body (`id`, `items.0.id`, an optional
leading `$.`). A string that is only `${name}` keeps the captured value's type, so `json: {createdDate: "${created}"}`
compares the value itself. A reference to a name nothing captured is an error, never an empty string.

On the .NET stand-in's write slice the Characterizer couldn't pin #89's contract without this: "createdDate set on
create and unchanged by PUT", and `Location` naming the created book, both need a value only the target knows.
"""
import contextlib
import contextvars
import re

_CASE = contextvars.ContextVar("afs_spec_captures", default=None)


@contextlib.contextmanager
def case():
    """The captures of the case being run: setup requests store into it, run_one reads it back."""
    store = {}
    token = _CASE.set(store)
    try:
        yield store
    finally:
        _CASE.reset(token)


def current():
    store = _CASE.get()
    return {} if store is None else store


REF = re.compile(r"\$\{([a-z_][a-z0-9_]*(?:\.[A-Za-z0-9_\-]+)*)\}")


class CaptureError(Exception):
    pass


def read(result, path):
    """The value at `path` in an answer (`headers.<name>`, or a dotted JSON path)."""
    path = path[2:] if path.startswith("$.") else path
    if path.startswith("headers."):
        name = path[len("headers."):].lower()
        headers = {k.lower(): v for k, v in (result.get("headers") or {}).items()}
        if name not in headers:
            raise CaptureError(f"the answer has no `{name}` header")
        return headers[name]
    value = result.get("json")
    if value is None:
        raise CaptureError(f"`{path}`: the answer has no JSON body")
    for part in path.split("."):
        if isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise CaptureError(f"`{path}` isn't in the answer's JSON body")
    return value


def capture(spec, result, into):
    """Store each `name: path` of a setup request's `capture` from its answer."""
    for name, path in (spec or {}).items():
        into[name] = read(result, path)


def fill(value, captures, result=None):
    """Replace `${name}` (and, given the case's answer, `${response.<path>}`) throughout a value."""
    def lookup(ref):
        if ref.startswith("response."):
            if result is None:
                raise CaptureError(f"`${{{ref}}}` refers to the case's answer, which only `then` can use")
            return read(result, ref[len("response."):])
        if ref not in captures:
            raise CaptureError(f"`${{{ref}}}`: nothing earlier in the case captured `{ref}`"
                               + (f" (captured: {', '.join(sorted(captures))})" if captures else ""))
        return captures[ref]

    if isinstance(value, str):
        whole = REF.fullmatch(value)
        if whole:
            return lookup(whole.group(1))
        return REF.sub(lambda m: str(lookup(m.group(1))), value)
    if isinstance(value, list):
        return [fill(v, captures, result) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, captures, result) for k, v in value.items()}
    return value


def uses_refs(value):
    return bool(REF.search(repr(value)))
