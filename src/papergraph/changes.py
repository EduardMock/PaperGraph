"""Change digest: which units each snapshot changed, and which commands were given in between."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter

FIRST_WORDS = 8
_ORIGIN = {"overleaf": "overleaf", "build": "build"}   # every other origin is a plain git commit
# Command -> its name in the digest. A sync's own bookkeeping commands are left out.
_COMMANDS = {"ProposeEdit": "edits proposed", "WithdrawEdit": "edits withdrawn", "SetBullets": "bullets set",
             "AcceptBullets": "acceptances", "RecordRendering": "renderings recorded",
             "AddLink": "links added", "RemoveLink": "links removed",
             "SetFlag": "flags", "SetNote": "notes", "DismissFinding": "findings dismissed",
             "IngestLiterature": "review notes taken in"}


def snapshot_changes(conn: sqlite3.Connection, last: int | None = None, since: str | None = None) -> list[dict]:
    """Newest first: {sha, date, committer, origin, subject, changed, added, retired, commands} per snapshot.
    `commands` are those given after the previous snapshot. A leading entry with sha None holds the
    commands since the newest snapshot. `since` keeps the snapshots after that commit."""
    snaps = conn.execute("SELECT * FROM snapshots ORDER BY id").fetchall()
    first = 0
    if since is not None:
        hits = [i for i, s in enumerate(snaps) if since and s["sha"].startswith(since)]
        if len(hits) != 1:
            raise ValueError(f"{since!r} is not a synced commit" if not hits else f"{since!r} is ambiguous")
        first = hits[0] + 1
    if last is not None:
        first = max(first, len(snaps) - last)
    units = {r["id"]: r for r in conn.execute("SELECT id, kind, title, label, text_plain, parent_id FROM units")}

    def state(snap: sqlite3.Row) -> dict[str, sqlite3.Row]:
        return {r["unit_id"]: r for r in conn.execute(
            "SELECT unit_id, text_hash, parent_id FROM unit_history WHERE snapshot_id=? ORDER BY ord", (snap["id"],))}

    def show(rows: list[sqlite3.Row]) -> list[dict]:
        out = []
        for r in rows:
            u, sec = units[r["unit_id"]], units.get(r["parent_id"])
            words = (u["text_plain"] or u["title"] or u["label"] or "").split()
            out.append({"id": u["id"], "kind": u["kind"], "section": sec["title"] if sec is not None else None,
                        "words": " ".join(words[:FIRST_WORDS]) + ("…" if len(words) > FIRST_WORDS else "")})
        return out

    def commands(lo: int, hi: int | None) -> dict[str, int]:
        found: Counter[str] = Counter()
        for name, payload in conn.execute("SELECT command, payload FROM events WHERE result='applied' AND seq > ? "
                                          "AND seq < ? ORDER BY seq", (lo, hi if hi is not None else 1 << 62)):
            if name == "DecideEdit":
                found[f"edits {json.loads(payload)['status']}"] += 1
            elif name in _COMMANDS:
                found[_COMMANDS[name]] += 1
        return dict(found)

    out = []
    before = state(snaps[first - 1]) if 0 < first < len(snaps) else {}
    for i in range(first, len(snaps)):
        s, now = snaps[i], state(snaps[i])
        out.append({
            "sha": s["sha"], "date": s["committed_at"], "committer": s["committer"],
            "origin": _ORIGIN.get(s["origin"], "git"), "subject": (s["message"] or "").split("\n", 1)[0],
            "changed": show([r for u, r in now.items() if u in before and before[u]["text_hash"] != r["text_hash"]]),
            "added": show([r for u, r in now.items() if u not in before]),
            "retired": show([r for u, r in before.items() if u not in now]),
            "first": i == 0,
            "commands": commands(snaps[i - 1]["synced_seq"] if i else 0, s["synced_seq"])})
        before = now
    tail = commands(snaps[-1]["synced_seq"], None) if snaps else {}
    if tail:
        out.append({"sha": None, "commands": tail})
    return out[::-1]


def change_lines(changes: list[dict]) -> list[str]:
    """The digest as text: one unindented heading per snapshot, indented lines below it."""
    out = []
    for c in changes:
        if c["sha"] is None:
            out.append("since the last snapshot")
        else:
            out.append(f"{c['sha'][:7]} {c['date']} {c['committer']} ({c['origin']}): {c['subject']}")
            if c["first"]:
                out.append(f"  first snapshot with {len(c['added'])} units")
            for what in ("changed", "added", "retired"):
                if not (c["first"] and what == "added"):
                    out += [f"  {what} {u['id']} {u['kind']} in {u['section'] or 'no section'}: {u['words']}" for u in c[what]]
        if c["commands"]:
            out.append("  commands: " + ", ".join(f"{n} {name}" for name, n in c["commands"].items()))
    return out
