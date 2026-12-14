"""Settings the plugin used to change and no longer does, and the one notice that asks the person about them; and the
re-run notice for the permission allow rules `orc-settings` offers.

The first migration is `autocompact-global`: older setups of this plugin offered to turn Claude Code's auto-compact
off for every session (`autoCompactEnabled: false` in the user settings). The plugin now holds auto-compaction off only
in orchestrator and seat sessions (`hooks/gate.sh block`), so a global `false` leaves every other session without it.
A person with that value is told until they revert it or keep it: a keep record under `<data dir>/migrations/` ends the
notice, and removing the record brings it back. The value is read, never written, here: the setup skill writes it.

The other two idents, `allow-rules-plugin` and `allow-rules-general`, are the `orc-settings` groups. A group is
pending while the person accepted it (any of its rules is in the user settings) and the installed list has rules the
file lacks or an outdated rule it still holds, and also while the file holds the group's old ask entries though none
of its allow rules (they still prompt a session that bypasses permissions). While old ask entries remain, the re-run
only removes, so the notice counts no additions then. A decline is a keep record bound to the settings file it was
made for (the name carries a hash of that path): two config dirs can share one plugin data dir, and each answers for
itself.
A decline silences the group for later additions; the record carries the list version it covered, and the notice comes
back when a later list drops a rule the person still holds (`stale`), until the person answers again. `unkeep` brings
it back at once.

Nothing here parses arguments or exits: `bin/orch-migrate` and the hooks do that.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os

from orchlib import allowrules, config, sessionstate

ALLOW_IDENTS = {"allow-rules-plugin": "plugin", "allow-rules-general": "general"}
IDENTS = ("autocompact-global",) + tuple(ALLOW_IDENTS)
ALLOW_LABELS = {"plugin": "the plugin's commands", "general": "the read-only Paradev list"}
SETTINGS_COMMAND = "/orc-settings"
KEEP_DIR = "migrations"
SETUP_COMMAND = "/orchestrator:orchestrator-setup"


def _check(ident):
    if ident not in IDENTS:
        raise ValueError("unknown migration %r (known: %s)" % (ident, ", ".join(IDENTS)))


def _bool_key(path):
    data = config.load_json_object(path)
    value = data.get("autoCompactEnabled") if data is not None else None
    return value if isinstance(value, bool) else None


def autocompact_global(env):
    """(path, value) of the user's global `autoCompactEnabled`, or None when neither file sets it as a boolean: the
    user `settings.json` decides alone when it sets the key, else the legacy global config does. A managed, project or
    environment layer is not the user's to change and is not looked at here."""
    path = config.user_settings_path(env)
    value = _bool_key(path)
    if value is not None:
        return path, value
    path, value = config.global_autocompact(env)
    return (path, value) if value is not None else None


def _overridden(env, managed_path):
    """A layer the person cannot revert from their own settings already decides: the environment's switches, or a
    managed settings file that sets the key."""
    if config._truthy(env.get("DISABLE_AUTO_COMPACT")) or config._truthy(env.get("DISABLE_COMPACT")):
        return True
    managed = managed_path if managed_path is not None else config.managed_settings_path()
    return _bool_key(managed) is not None


def keep_path(data_dir, ident, settings_path=None):
    """The record of one ident. An allow ident's record is per settings file (`settings_path`, required for it)."""
    _check(ident)
    if ident in ALLOW_IDENTS:
        if not settings_path:
            raise ValueError("%s needs the settings file its record belongs to" % ident)
        tag = hashlib.sha1(os.path.realpath(settings_path).encode("utf-8")).hexdigest()[:12]
        return os.path.join(data_dir, KEEP_DIR, "%s.%s.keep" % (ident, tag))
    return os.path.join(data_dir, KEEP_DIR, ident + ".keep")


def kept(data_dir, ident, settings_path=None):
    """Whether a keep record exists; with no data dir there is nowhere one could be."""
    return bool(data_dir) and os.path.exists(keep_path(data_dir, ident, settings_path))


def _allow_list(env):
    """`(settings path, the permissions.allow list, the permissions.ask list)`; allow is None when the file or its
    `permissions` object is not usable or `allow` is not a list, and [] when `permissions` has no `allow` key (an ask
    list can outlive the allow list a person deleted). ask is [] when it is absent or odd (an ask list that is not a
    list adds no protection)."""
    path = config.user_settings_path(env)
    data = config.load_json_object(path)
    perms = data.get("permissions") if data else None
    if not isinstance(perms, dict):
        return path, None, []
    allow, ask = perms.get("allow", []), perms.get("ask")
    return path, allow if isinstance(allow, list) else None, ask if isinstance(ask, list) else []


def _covered_version(data_dir, ident, settings_path, default):
    """The list version a decline covered; `default` when the record carries none (an unreadable record stays silent)."""
    try:
        with open(keep_path(data_dir, ident, settings_path), encoding="utf-8") as fh:
            value = json.load(fh).get("latest")
    except (OSError, ValueError, AttributeError):
        return default
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _dropped_after(group, key, entries, version):
    """How many of `entries` (a settings list) are rules of `group` under `key` that a list newer than `version`
    dropped: a rule the list before a newer one had and that newer one lacks."""
    history = allowrules.HISTORY[group]
    held = set()
    for i, entry in enumerate(history):
        if entry[0] <= version or i == 0:
            continue
        gone = {allowrules._norm(r) for r in allowrules._of(history[i - 1], key)} - {
            allowrules._norm(r) for r in allowrules._of(entry, key)}
        held |= gone
    return sum(1 for e in entries if isinstance(e, str) and allowrules._norm(e) in held)


def allow_groups(env, data_dir):
    """`(settings path, {ident: (missing, stale)})`: the allow groups the person accepted whose installed list has
    rules the file lacks (`missing`, the ones a re-run would add) or an outdated rule it holds (`stale`, ones it would
    remove). Both counts include the ask list: an ask entry a newer list dropped counts as stale (no current list has
    one, so every ask entry an earlier version wrote is). While the file holds old ask entries the re-run only removes
    (allowrules.status `removes_only`), so the group is told as `(0, stale)`, also when none of its allow rules is
    left: such an entry still prompts a session that bypasses permissions. A group declined for this settings file shows
    again only for a rule dropped by a list newer than the one the decline covered, and then as `(0, stale)`. A
    missing, unreadable or odd file has none. A rule also listed under `permissions.allow`'s deny twin
    `permissions.deny` still counts as missing: the re-run adds it and says so."""
    path, allow, ask = _allow_list(env)
    out = {}
    if allow is None:
        return path, out
    for ident, group in ALLOW_IDENTS.items():
        st = allowrules.status(allow, group, ask=ask)
        missing = len(st["missing"]) + len(st["ask_missing"])
        stale = len(st["stale"]) + len(st["ask_stale"])
        if st["removes_only"]:
            missing = 0  # the re-run only removes while old ask entries remain (allowrules.status)
        elif not st["accepted"] or not (missing or stale):
            continue
        if not kept(data_dir, ident, path):
            out[ident] = (missing, stale)
        else:
            covered = _covered_version(data_dir, ident, path, st["latest"])
            later = (_dropped_after(group, "allow", st["stale"], covered)
                     + _dropped_after(group, "ask", st["ask_stale"], covered))
            if later:
                out[ident] = (0, later)
    return path, out


def ident_state(env, data_dir, ident, managed_path=None):
    """`pending`, `kept` or `clear` for one ident."""
    _check(ident)
    if ident in ALLOW_IDENTS:
        path, groups = allow_groups(env, data_dir)
        if ident in groups:
            return "pending"
        return "kept" if kept(data_dir, ident, path) else "clear"
    return "pending" if ident in pending_found(env, data_dir, managed_path)[0] else (
        "kept" if kept(data_dir, ident) else "clear")


def keep_ident(env, data_dir, ident, now, managed_path=None):
    """Record the person's answer; the text for `orch-migrate keep`. `autocompact-global` records only while it is
    pending (nothing to keep otherwise: `not pending`). An allow group's decline is written whenever it is made,
    pending or not: a person with one hand-written rule reads as having accepted a list that a later release
    extends, and the decline has to be on disk by then. Raises OSError when the record cannot be written."""
    _check(ident)
    if ident in ALLOW_IDENTS:
        path, allow, _ask = _allow_list(env)
        latest = allowrules.status(allow or [], ALLOW_IDENTS[ident])["latest"]
        keep(data_dir, ident, path, now, latest=latest)
        return "kept: %s" % ident
    waiting, found = pending_found(env, data_dir, managed_path)
    if ident not in waiting or found is None:
        return "not pending: %s" % ident
    keep(data_dir, ident, found[0], now)
    return "kept: %s" % ident


def pending_found(env, data_dir, managed_path=None):
    """`(idents, found)`: the migrations that still need an answer, and the one `autocompact_global` read they came
    from. A caller that needs the file's path takes it from `found` instead of reading again: the file is rewritten
    while sessions start, so a second read can find it unreadable. `idents` is empty whenever `found` is None."""
    found = autocompact_global(env)
    if found is None or found[1] is not False or _overridden(env, managed_path):
        return [], found
    return ([] if kept(data_dir, "autocompact-global") else ["autocompact-global"]), found


def pending(env, data_dir, managed_path=None):
    """The migrations that still need an answer: the global value is `false`, nothing overrides it and no keep record
    exists. A revert ends it by changing the value, so there is no done-flag. The accepted allow groups with rules to
    re-offer follow."""
    return pending_found(env, data_dir, managed_path)[0] + list(allow_groups(env, data_dir)[1])


def _autocompact_notice(env, data_dir, managed_path, lead):
    idents, found = pending_found(env, data_dir, managed_path)
    if "autocompact-global" not in idents or found is None:
        return None
    path = found[0]
    return ("%sauto-compact is off in your user settings (autoCompactEnabled is set to false in %s); a project's own "
            "settings can still turn it on. The plugin now holds it off only in orchestrator and seat sessions. To "
            "turn it back on for normal sessions, or to keep it off and stop this notice, run %s (step Auto-compact)."
            % (lead, path, SETUP_COMMAND))


def _label(group, allow):
    """The group's name in the notice. The general group's also names the gh reads while the file holds one that
    the re-run removes: the list no longer offers any, and a hand-written gh rule would otherwise go under a Paradev
    name."""
    stale = allowrules.status(allow or [], group)["stale"] if group == "general" else []
    if any(e.startswith("Bash(gh ") for e in stale):
        return ALLOW_LABELS[group] + " and its dropped gh reads"
    return ALLOW_LABELS[group]


def _allow_notice(env, data_dir, lead, show_allow=None):
    path, groups = allow_groups(env, data_dir)
    if not groups or (show_allow is not None and not show_allow()):
        return None
    allow = _allow_list(env)[1]
    parts = []
    for ident, (missing, stale) in groups.items():
        what = []
        if missing:
            what.append("%d to add" % missing)
        if stale:
            what.append("%d to remove" % stale)
        parts.append("%s (%s)" % (_label(ALLOW_IDENTS[ident], allow), ", ".join(what)))
    return ("%sthe permission rules you allowed in %s are behind this plugin version's lists: %s. Run %s to review "
            "each diff; answering no to a group there stops this notice for it."
            % (lead, path, "; ".join(parts), SETTINGS_COMMAND))


def notice(env, data_dir, managed_path=None, lead="orchestrator plugin: ", show_allow=None):
    """The notice text, one line per pending thing, else None: the auto-compact line while `autocompact-global` is
    pending, and one line for the allow groups to re-run. The wording names the file found, so it never claims the
    setup wrote a value it only offered to write (or one in a file it never touches), and it never prints a rule. Each
    line is built alone: a fault in one leaves the other. `show_allow`, when given, is called only when the allow line
    is due and returns False to leave that line out (a seat session is not told). `lead` begins each line: `orch-boot` passes its `-> `."""
    lines = []
    for build in (lambda: _autocompact_notice(env, data_dir, managed_path, lead),
                  lambda: _allow_notice(env, data_dir, lead, show_allow)):
        try:
            line = build()
        except Exception:
            line = None
        if line:
            lines.append(line)
    return "\n".join(lines) or None


def keep(data_dir, ident, seen_path, now, latest=None):
    """Record that the person chose to keep the value (or declined the group); returns the record's path. Raises
    ValueError for an unknown ident and OSError when the record cannot be written. For an allow ident `seen_path` is
    the settings file the record belongs to and `latest` the list version the decline covered."""
    path = keep_path(data_dir, ident, seen_path)
    directory = os.path.dirname(path)
    if not sessionstate.safe_dir(directory):
        raise OSError("cannot use %s" % directory)
    stamp = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            record = {"at": stamp, "path": seen_path}
            if latest is not None:
                record["latest"] = latest
            json.dump(record, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def unkeep(data_dir, ident, settings_path=None):
    """Remove the keep record; True when there was one. Raises OSError when it cannot be removed (the data dir's
    `migrations` is not a usable folder, or is read-only)."""
    try:
        os.remove(keep_path(data_dir, ident, settings_path))
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True
