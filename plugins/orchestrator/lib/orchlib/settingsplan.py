"""One `orch-settings-merge` run: the files an operation reads, its plan, the lines the plan prints and the writes
`apply` makes. The bin parses the arguments and maps the exceptions raised here (`settingsmerge`'s `Managed`,
`Refused`, `Stale`, an `OSError`, and `ApplyFailed`) to its exit codes, so the run's logic has one home here.

A JSON settings change prints as `settingsmerge.change_lines` (each changed value, never a kept one: the file can hold
a token); the policy and profile files print as a unified diff, since they are read into sessions by design."""
from __future__ import annotations

import os

from orchlib import allowrules, config, settingsmerge as sm

# The operations whose value decides what is written, so it is part of what was approved: a plan for
# `set-autocompact false` must not license `set-autocompact true`.
VALUED = ("set-autocompact", "add-directory", "allow-rules")


class ApplyFailed(Exception):
    """A write failed (`settingsmerge.WriteFailed`) or was refused (`settingsmerge.Managed`): `cause`, the paths written
    before it (`done`) and the lines printed so far (`lines`)."""

    def __init__(self, cause, done, lines):
        Exception.__init__(self, str(cause))
        self.cause, self.done, self.lines = cause, done, lines


class Plan(object):
    """What `compute` found: the edits (`(path, old, new)`), their kind (`json` or `text`), the fingerprint (`seen`)
    and what the lines need."""

    def __init__(self, **fields):
        self.__dict__.update(fields)


def _inputs(env, cwd, op, value, managed, protected):
    """Every file whose bytes decide the plan, so the fingerprint covers them."""
    if op == "retire-hook":
        scanned = sm.handhook.settings_paths(env, cwd, managed_path=managed)
        # The scripts those hooks run are read to recognise a renamed seam hook, so they decide what is retired.
        # A managed file's hooks only ever produce the `managed:` report, never a write, so its scripts stay out.
        editable = [p for p in scanned if sm.managed_alias(p, protected) is None]
        return scanned + sm.handhook.candidate_scripts(editable, base=cwd)
    if op in VALUED:
        return [sm.user_settings_path(env)]
    source = os.path.realpath(value)  # the same file, however it was spelled
    if op == "write-profile":
        return [sm.profile_target(cwd), source]
    if op == "write-profile-local":
        personal = sm.repoid.personal_profile_path(env, cwd)  # None while the remote is ambiguous: refused below
        return [personal, source] if personal else [source]
    return [sm.policy_path(env), source]


def compute(env, cwd, op, value):
    """The plan for `op` with `value`; raises what the planners raise, and `Stale` when a file moved meanwhile."""
    managed = env.get("ORCH_MANAGED_SETTINGS") or config.managed_settings_path()
    protected = sm.managed_paths(managed)
    kind, backup_dir, managed_found, leftovers = "json", None, [], []
    inputs = _inputs(env, cwd, op, value, managed, protected)
    what = [op] + ([value] if op in VALUED else [])
    before = sm.fingerprint(inputs, what)
    if op == "retire-hook":
        edits, managed_found, leftovers = sm.plan_retire_hook(env, cwd, managed)
    elif op == "set-autocompact":
        edits = sm.plan_autocompact(env, value == "true")
    elif op == "add-directory":
        edits = sm.plan_add_directory(env, value)
    elif op == "allow-rules":
        edits = sm.plan_allow_rules(env, value)
    elif op == "write-policy":
        edits, kind = sm.plan_policy(env, value), "text"
    elif op == "write-profile":
        edits, kind = sm.plan_profile(env, cwd, value), "text"
        backup_dir = sm.profile_backup_dir(env, cwd)
        sm.check_backup_dir(backup_dir, config.config_dir(env))  # the plan refuses what the apply would
    elif op == "write-profile-local":
        edits, kind = sm.plan_profile_local(env, cwd, value), "text"
    else:
        edits, kind = sm.plan_remove_policy(env, value), "text"
    sm.refuse_managed(edits, protected)  # every operation, whichever file it targets: managed is never edited
    if sm.fingerprint(inputs, what) != before:  # a file moved while the plan was being computed
        raise sm.Stale("a file changed while the plan was computed")
    return Plan(env=env, cwd=cwd, op=op, value=value, managed=managed, protected=protected, kind=kind,
                backup_dir=backup_dir, edits=edits, managed_found=managed_found, leftovers=leftovers,
                seen=sm.combine(before, sm.output_fingerprint(edits)),
                changes=[(p, o, n) for p, o, n in edits if o != n])


def head_lines(p):
    """The lines printed before the fingerprint is checked: the resolved profile target and each managed finding."""
    out = ["target: %s" % p.edits[0][0]] if p.op == "write-profile" else []  # where it lands, for the reader
    for finding in p.managed_found:
        where = finding["file"]
        if finding["managed"] != where:
            where = "%s (the managed settings file %s)" % (where, finding["managed"])
        out.append("managed: %s carries a %s hook (%s); managed settings are never edited here, ask an administrator"
                   % (where, finding["event"], finding["command"]))
    return out


def _notes(p):
    if p.op != "allow-rules":
        return []
    user = sm.user_settings_path(p.env)
    notes = ["note: %s is also in permissions.%s of %s, which outranks allow, so it keeps %s" % (
        rule, key, user, "asking" if key == "ask" else "being refused")
        for rule, key in sm.allow_conflicts(p.env, p.value)]
    notes += ["note: %s in permissions.allow of %s allows %s, which this group does not allow and an earlier "
              "version stopped with an ask entry this one does not write (this note did not read the file's ask "
              "or deny entries, nor a project's or local settings); remove it by hand if that is not meant" % (
                  entry, user, allowrules.UNGUARDED_WHAT[p.value])
              for entry in sm.unguarded_allows(p.env, p.value)]
    return notes


def _override_note(p):
    if p.op != "set-autocompact":
        return None
    override = sm.autocompact_override(p.env, p.cwd, p.managed, p.value == "true")
    if not override:
        return None
    return ("note: %s sets autoCompactEnabled to %s and takes precedence over the user settings, so the effective "
            "value stays %s after this change" % (override[0], str(override[1]).lower(), str(override[1]).lower()))


def body_lines(p, mode):
    """The change and its notes; with no change, or in `plan`, it ends with the `fingerprint:` line."""
    notes, override = _notes(p), _override_note(p)
    if not p.changes:
        out = ["no change"]
        where = sm.autocompact_where(p.env, p.value == "true") if p.op == "set-autocompact" else None
        if where:
            out.append("where: %s holds autoCompactEnabled=%s (a legacy location: any settings file that sets the "
                       "key takes precedence over it)" % (where, p.value))
        if override:
            out.append(override)  # a no-change plan still hides the winner unless the note says so
        return out + notes + ["fingerprint: %s" % p.seen]
    out = []
    for path, old, new in p.changes:
        if p.kind == "json":
            out.extend(sm.change_lines(path, old, new))
            continue
        shown = sm.diff(path, old, new)
        # a file without a final newline must not swallow the next line
        out.extend((shown if shown.endswith("\n") else shown + "\n")[:-1].split("\n"))
    if override:
        out.append(override)
    out.extend(notes)
    if mode == "plan":
        if p.leftovers:
            out.extend(p.leftovers + [sm.LEFTOVER_NOTE])
        out.append("fingerprint: %s" % p.seen)
    return out


def unwritable(p):
    """The first file to change that cannot be written, else None."""
    for path, _old, _new in p.changes:
        if not sm.writable(path):
            return path
    return None


def apply(p):
    """Write each change (backed up, verified, the original kept on a failure); the lines to print. Raises
    `ApplyFailed` at the first write that fails or is refused."""
    lines, done = [], []
    for path, old, new in p.changes:
        verify = sm.verify_json(new) if p.kind == "json" else sm.verify_text(new)
        try:
            backup = sm.apply_edit(path, old, new, verify, managed=p.protected, backup_dir=p.backup_dir,
                                   backup_root=config.config_dir(p.env))
        except (sm.WriteFailed, sm.Managed) as exc:
            raise ApplyFailed(exc, done, lines)
        done.append(path)
        lines.append("wrote %s%s" % (path, " (backup %s)" % backup if backup else ""))
    if p.leftovers:
        lines.extend(p.leftovers + [sm.LEFTOVER_NOTE])  # what stays on disk, once the entries are gone
    return lines
