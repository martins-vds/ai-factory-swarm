"""Reading a quirk draft (`.migration/quirks/<id>.md`, afs-quirk-ticket): one parser for afs-quirk-open, which opens
it, and check_return_contract, which checks a deleted draft was opened (M7, adopt#35)."""
import re

IMPACT = re.compile(r"^## Impact\s*$(.*?)(?=^## |\Z)", re.M | re.S)
CAP_ID = re.compile(r"[A-Za-z0-9][\w.-]*")


def capabilities(text):
    """The ledger ids on the *Impact* section's `Ledger capabilities:` line: backticked ids, or, with none, bare
    comma- or space-separated ids (adopt#35's draft listed `book.create, book.update, book.delete` bare, and
    afs-quirk-open refused it)."""
    impact = IMPACT.search(text or "")
    line = re.search(r"Ledger capabilities:(.*)", impact.group(1)) if impact else None
    if not line:
        return []
    ticked = re.findall(r"`([^`]+)`", line.group(1))
    if ticked:
        return ticked
    return [t for t in re.split(r"[,\s]+", line.group(1).strip().rstrip(".")) if CAP_ID.fullmatch(t)]
