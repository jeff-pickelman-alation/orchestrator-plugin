"""The plugin-update notice: what `orch-notify update` writes into a peer's inbox, and the hint a receiver prints for it.

The notice is a peer item (its file name starts with the peer label), so it stays a peer's data. Its header block, the
lines before the first blank line, carries `Kind:`, `Plugin:`, `Version:` and `Urgency:`. The receiver reads only that
block, so a body written with `orch-notify send` cannot pose as a notice. The only fact taken on the sender's word is
the urgency, which stands for the human's instruction; the version is re-derived from the receiver's own installed
plugin record (`pluginupdate`), which a session on the same machine shares with the sender.
"""
import os
import re

from orchlib import address, inbox, pluginupdate

KIND = "plugin-update"
URGENCIES = ("soon", "convenience")
DEFAULT_URGENCY = "convenience"  # a plain "please update" carries no urgency, and the gentler one is the safe guess
TITLE = "Plugin update notice"
BELL = "plugin update notice"
READ_BYTES = 8192
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
REFERENCE = pluginupdate.REFERENCE

# What each urgency asks of the receiver, mapped onto the re-seat outcome of the reference above. A receiver that does
# not hold `reseat-self` asks its human to clear it instead.
ASK = {
    "soon": "finish the item you are on, then re-seat (reseat-self, if you hold it) or ask your partner to clear you",
    "convenience": "re-seat at your next seam or boundary (reseat-self, if you hold it), or ask your partner to clear "
                   "you then",
}


def plugin_facts(plugin_root, env):
    """(plugin, marketplace, installed version) of the plugin this script runs from. BadInput when any is unreadable or
    not a plain token: the notice must not carry a value the sender typed, or one that is not one line."""
    found = pluginupdate.running(plugin_root)
    if found is None:
        raise address.BadInput("cannot name the plugin: this script is not running from a plugin cache folder")
    plugin, marketplace = found[0], found[1]
    installed = pluginupdate.installed_version(env, plugin, marketplace)
    if installed is None:
        raise address.BadInput("cannot read the installed version of %s@%s from installed_plugins.json"
                               % (plugin, marketplace))
    for value in (plugin, marketplace, installed):
        if not _TOKEN_RE.fullmatch(value):
            raise address.BadInput("the plugin record holds a value that is not a plain name or version: %r" % value)
    return plugin, marketplace, installed


def header_lines(plugin, marketplace, version, urgency):
    """The machine-readable lines the sender's header carries."""
    return ["Kind: %s" % KIND, "Plugin: %s@%s" % (plugin, marketplace), "Version: %s" % version,
            "Urgency: %s" % urgency]


def body(plugin, version, urgency, about_text):
    """The human-readable part: who asked, what to do, and the optional what-changed text."""
    lines = ["Plugin %s %s is installed on this machine (read by the sender's command)." % (plugin, version),
             "Urgency %s, as the sender set it (`convenience` when its human named none). Your own installed version "
             "is re-read by your commands: act on what they say." % urgency,
             "Read %s for the outcome per seat." % REFERENCE, ""]
    if about_text:
        lines += ["What changed:", ""]
        return "\n".join(lines) + "\n" + about_text
    return "\n".join(lines)


def parse(path):
    """{'plugin', 'marketplace', 'version', 'urgency'} from a notice's header block, or None when the item is not a
    well-formed notice (unreadable, no `Kind: plugin-update`, a missing or odd field): the caller falls back to the
    generic peer hint."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(READ_BYTES)
    except OSError:
        return None
    # Cut at the blank line in bytes, then decode: the read may end inside a multi-byte character of the body.
    text = raw.split(b"\n\n", 1)[0].decode("utf-8", "replace")
    fields = {}
    for line in text.splitlines():
        if not line.strip():
            break
        key, sep, value = line.partition(": ")
        if sep and key in ("Kind", "Plugin", "Version", "Urgency") and key not in fields:
            fields[key] = value.strip()
    if fields.get("Kind") != KIND or fields.get("Urgency") not in URGENCIES:
        return None
    name, at, marketplace = fields.get("Plugin", "").partition("@")
    version = fields.get("Version", "")
    if not (at and _TOKEN_RE.fullmatch(name) and _TOKEN_RE.fullmatch(marketplace) and _TOKEN_RE.fullmatch(version)):
        return None
    return {"plugin": name, "marketplace": marketplace, "version": version, "urgency": fields["Urgency"]}


def _ahead(version, installed):
    """True when `version` is newer than `installed`, or when the two cannot be compared (dotted numbers only), so the
    caveat to check the config dir errs toward being said."""
    try:
        return tuple(int(p) for p in version.split(".")) > tuple(int(p) for p in installed.split("."))
    except ValueError:
        return True


def _sender(path):
    """The domain the item's name says it is from (the sender chose it), or `a peer`. Only a plain seat name prints."""
    match = inbox.ITEM_RE.match(os.path.basename(path))
    seat = match.group("seat") if match else ""
    if match and inbox.SEAT_RE.fullmatch(seat) and seat.startswith("peer-") and len(seat) > len("peer-"):
        return seat[len("peer-"):]
    return "a peer"


def hint(path, plugin_root, env, reconcile=False):
    """The `->` line for a plugin-update notice at `path`, or None when the item is not a well-formed notice or this
    session's own plugin version cannot be read (the generic peer hint then applies). `reconcile` is an item an earlier
    holder claimed and never marked done. It never raises.

    Any session can write a peer item, so the urgency is the sender's own setting (the human's instruction relayed, or the default): the line says
    so, and it only schedules the re-seat that the receiver's own install record already says is due."""
    try:
        note = parse(path)
        if note is None:
            return None
        found = pluginupdate.running(plugin_root)
        if found is None or (found[0], found[1]) != (note["plugin"], note["marketplace"]):
            return None
        installed = pluginupdate.installed_version(env, found[0], found[1])
        if installed is None:
            return None
        running = found[2]
        done = ("an earlier holder claimed this: if you have not acted on it, do, then mark it done" if reconcile
                else "the session that re-seats then claims this, replies to the sender that it is current, then done")
        if installed == running:
            other = ""
            if note["version"] != installed and _ahead(note["version"], installed):
                # a receiver under another config dir keeps its own install record
                other = (" (the note says %s: your install record here says %s, so if your config dir is not the "
                         "sender's, check `claude plugin list`)" % (note["version"], installed))
            elif note["version"] != installed:
                other = " (the note's %s is older: nothing to do)" % note["version"]
            return ("  -> a plugin update notice for %s, but this session already runs %s, the installed version "
                    "here%s: %s" % (note["plugin"], running, other,
                                    "mark it done" if reconcile else "claim it, reply that you are current, then done"))
        differs = ""
        if note["version"] != installed:
            differs = (" (the note says %s; your own read says %s: trust yours)" % (note["version"], installed))
        return ("  -> plugin %s %s is installed, this session runs %s%s; urgency %s (set by the sender, who may be "
                "relaying your partner; relayed by %s): %s; %s (%s)"
                % (note["plugin"], installed, running, differs, note["urgency"], _sender(path),
                   ASK[note["urgency"]], done, REFERENCE))
    except Exception:  # advisory: a failed hint is the generic peer line, never a failed boot or list
        return None
