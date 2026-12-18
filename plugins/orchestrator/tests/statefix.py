"""A data dir holding one old file of every kind the plugin keeps there, and a snapshot of a folder's tree: the guard
that a command given a folder that is not the plugin's own (or one it cannot vouch for) removes nothing in it. A
remover added later fails it too, as long as it removes something of a kind listed here."""
import os

OLD_SECONDS = 40 * 86400  # past every age limit the plugin prunes by (14 days, 24 hours, 60 seconds)


def plant(folder, session, now):
    """Plant every kind of state file in `folder`, `session`'s own hold record and watch included, all older than
    every prune limit. Returns the snapshot taken after planting."""
    entry = "0123456789abcdef"
    files = [
        "active/S-old", "active/" + session + "-other",
        "seam/S-old.soft", "seam/S-old.3", "seam/%s.soft" % session,
        "held/S-old", "held/" + session,
        "banner/S-old",
        "claim/" + "a" * 32,
        "watch/S-old/" + entry, "watch/S-empty/stray", "watch/.S-x.tmp.1/" + entry, "watch/%s/%s" % (session, entry),
        "sessions/old.json", "sessions/orphan.lock", "sessions/a.json.tmp.1",
        "pointers/old.json", "pointers/x.json.tmp.1",
    ]
    for rel in files:
        path = os.path.join(folder, rel)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"origin": "/gone/records", "created": 0}' if "/watch/" in "/" + rel else "{}")
    old = now - OLD_SECONDS
    for top, dirs, names in os.walk(folder, topdown=False):
        for name in names + dirs:
            os.utime(os.path.join(top, name), (old, old))
    return tree(folder)


def tree(folder):
    """Every path below `folder`, relative, folders with a trailing `/`."""
    out = set()
    for top, dirs, names in os.walk(folder):
        rel = os.path.relpath(top, folder)
        for name in dirs:
            out.add(os.path.normpath(os.path.join(rel, name)) + "/")
        for name in names:
            out.add(os.path.normpath(os.path.join(rel, name)))
    return out
