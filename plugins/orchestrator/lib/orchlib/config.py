"""Seam configuration: thresholds from userConfig, and the auto-compact resolution.

The thresholds live in exactly one place, the core plugin.json `userConfig` defaults. Claude Code exports a
`CLAUDE_PLUGIN_OPTION_<KEY>` variable only for options that have been set (a fresh install exports none), so
anything unset falls back to the default declared in the manifest.
"""
from __future__ import annotations

import json
import os
import re
import sys

SOFT_VAR = "CLAUDE_PLUGIN_OPTION_SEAM_SOFT"
HARD_VAR = "CLAUDE_PLUGIN_OPTION_SEAM_HARD"
ENABLED_VAR = "CLAUDE_PLUGIN_OPTION_SEAM_WARN_ENABLED"
POLICY_NAME = "orchestrator-policy.md"
PROSE_ASK_VAR = "CLAUDE_PLUGIN_OPTION_PROSE_ASK_CHECK"
HOLD_VAR = "CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD"
# macOS reaches the data volume's folders (/Users among them) under this path as well as under /.
DATA_ROOT = "/System/Volumes/Data"


def config_dir(env):
    """The Claude config dir: $CLAUDE_CONFIG_DIR, else ~/.claude."""
    return env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def backend_terminal(env):
    """The workspace backend's terminal id this process runs in ($SUPERSET_TERMINAL_ID, else $PARADEV_TERMINAL_ID), or
    None outside one. The one order every reader of the variable uses."""
    return env.get("SUPERSET_TERMINAL_ID") or env.get("PARADEV_TERMINAL_ID") or None


def own_session(flag, env):
    """The session a command acts for: `$CLAUDE_CODE_SESSION_ID` when it is set, else `flag` (None when neither is).
    Raises ValueError when both are set and differ. A command pre-allowed by an allow rule runs with no prompt, so a
    flag must not point it at a session it does not run in; removing the variable takes a prefix (`env -u`, `export`)
    that the rule does not cover, so it asks."""
    own = env.get("CLAUDE_CODE_SESSION_ID") or None
    if own and flag and flag != own:
        raise ValueError("--session %s is not this session (%s)" % (flag, own))
    return own or flag or None


def foreign_session(claimed, env):
    """Whether a hook payload's `session_id` names a session other than the one this process runs in. A real hook
    always has the two equal (`docs/platform-notes.md` § Hook gating and session ids); with no variable there is
    nothing to compare against, so nothing is foreign."""
    own = env.get("CLAUDE_CODE_SESSION_ID")
    return bool(own) and claimed != own


def home_dir(env):
    """$HOME from `env`, else the account's home folder."""
    return env.get("HOME") or os.path.expanduser("~")


def _forms(p):
    """`p` made absolute, and `p` resolved through symlinks."""
    return {os.path.normpath(os.path.abspath(p)), os.path.realpath(p)}


def _identity(p):
    """(device, inode) of `p`, or None when it cannot be read."""
    try:
        st = os.stat(p)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _ancestors(p):
    """`p` resolved, then every folder above it up to `/`."""
    here = os.path.realpath(p)
    found = [here]
    while os.path.dirname(here) != here:
        here = os.path.dirname(here)
        found.append(here)
    return found


def _spellings(paths):
    """Each of `paths`, plus its resolved form's spelling under `DATA_ROOT` when that folder exists."""
    found = list(paths)
    if os.path.isdir(DATA_ROOT):
        found += [DATA_ROOT + os.path.realpath(p) for p in paths]
    return found


def too_broad(path, protected):
    """Whether `path` is `/`, one of `protected`, or a folder above one of them. Such a folder covers every project
    below it, so a rule or pointer keyed on it reaches sessions in all of them.

    Compared as given (made absolute) and resolved through symlinks, each protected path too, and also by identity
    (device and inode), since a resolved path is still one spelling among several: on a case-insensitive volume
    `/users/<name>` names the home folder. Where `DATA_ROOT` exists (macOS), each protected path's spelling under it
    (`/System/Volumes/Data/Users/<name>`) is guarded as well, with its ancestors: `/System/Volumes/Data` holds the
    home folder without being one of its ancestors by path or by identity. An empty protected entry guards nothing."""
    protected = [p for p in protected if p]
    guarded = set()
    for p in _spellings(protected):
        guarded |= _forms(p)
    for form in _forms(path):
        if form == os.sep:
            return True
        prefix = form.rstrip(os.sep) + os.sep
        if any(g == form or g.startswith(prefix) for g in guarded):
            return True
    mine = _identity(path)
    if mine is None:
        return False
    return mine in {_identity(a) for p in _spellings(protected) for a in _ancestors(p)}


def too_broad_worktree(path, env=None):
    """Whether a roster row's `worktree=` `path` is `/`, `$HOME`, the config dir or a folder above one. A row is plain
    text any session can write, and a watch or a mark keyed on such a worktree reaches every session below it, so
    `roster add` and `set` refuse it and the SessionStart match and check-in's candidates skip it (`too_broad`)."""
    env = os.environ if env is None else env
    return too_broad(path, [home_dir(env), config_dir(env)])


def matchable_worktree(path, env=None):
    """Whether a roster row's `worktree=` `path` may claim a session: not `too_broad_worktree`, and a checkout root
    (it holds a `.git` entry). A folder of worktrees has none, and a row naming it would claim every session below
    it. Looked at when a session is matched, not when the row is written: a row can precede its worktree."""
    return (isinstance(path, str) and bool(path) and not too_broad_worktree(path, env)
            and os.path.lexists(os.path.join(path, ".git")))


GIT_WALK = 64  # folders `checkout_root` climbs looking for a `.git`


def checkout_root(path):
    """The nearest folder at or above `path` (resolved) that holds a `.git` entry, a directory or a linked worktree's
    or submodule's file, or None within `GIT_WALK` folders. Read from the file system, never by starting git: the
    SessionStart hook calls it."""
    try:
        here = os.path.realpath(path)
    except (TypeError, ValueError):
        return None
    for _ in range(GIT_WALK):
        if os.path.lexists(os.path.join(here, ".git")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent
    return None


def claims(worktree, cwd):
    """Whether a matchable row `worktree` claims a session in `cwd`: it is `cwd`'s own checkout root (compared by
    identity, else resolved path), climbing past a submodule to the checkout that holds it. Not a prefix test: a main
    checkout often holds other worktrees (`<repo>/.claude/worktrees/<x>`), and a row naming it would otherwise claim
    every session in them; a linked worktree or a clone of its own stops the climb. The caller checks
    `matchable_worktree` once per row."""
    root = checkout_root(cwd) if isinstance(cwd, str) and cwd else None
    theirs = _identity(worktree)
    while root is not None:
        mine = _identity(root)
        if (mine == theirs) if mine is not None and theirs is not None else root == os.path.realpath(worktree):
            return True
        parent = os.path.dirname(root)
        if parent == root or not _is_submodule(root):
            return False
        root = checkout_root(parent)
    return False


def _is_submodule(root):
    """Whether the checkout at `root` is a submodule: its `.git` is a file naming a git dir under a `modules` folder
    (`gitdir: ../.git/modules/<name>`), where a linked worktree's names one under `worktrees`."""
    try:
        with open(os.path.join(root, ".git"), encoding="utf-8") as fh:
            first = fh.read(4096).partition("\n")[0].strip()
    except (OSError, ValueError):
        return False
    if not first.startswith("gitdir:"):
        return False
    parts = os.path.normpath(first[len("gitdir:"):].strip()).replace(os.sep, "/").split("/")
    return "modules" in parts and "worktrees" not in parts


def inside(path, folder):
    """Whether `path` is `folder` or a folder below it: as given, resolved, or by identity (`too_broad` says why)."""
    if not folder:
        return False
    within = _forms(folder)
    for form in _forms(path):
        if any(form == f or form.startswith(f.rstrip(os.sep) + os.sep) for f in within):
            return True
    target = _identity(folder)
    return target is not None and any(_identity(a) == target for a in _ancestors(path))


def resolved_inside(path, folder):
    """Whether `path` is `folder` or below it once both are resolved through symlinks: the test for letting a path
    in. `inside` is the test for keeping one out: it also accepts the path as given, so `<folder>/link/x` with `link`
    pointing elsewhere would pass it. A spelling that resolves differently (another case on a case-insensitive
    volume) is not inside, which only refuses more."""
    if not folder:
        return False
    real, top = os.path.realpath(path), os.path.realpath(folder)
    return real == top or real.startswith(top.rstrip(os.sep) + os.sep)


def allow_roots(folders, env):
    """`folders` resolved, in order and without repeats, as the folders `resolved_inside` may let a path into: an empty
    entry and any that is `/`, `$HOME`, the config dir or a folder above one (`too_broad_worktree`) is dropped, so a
    `--dir ~` or a `records-root: ~` widens nothing."""
    roots = []
    for folder in folders:
        real = os.path.realpath(folder) if folder else None
        if real and real not in roots and not too_broad_worktree(real, env):
            roots.append(real)
    return roots


def user_settings_path(env):
    """The user `settings.json` of the running session's config dir."""
    return os.path.join(config_dir(env), "settings.json")


def listing_refused(path, env):
    """Whether `path` must not go on `additionalDirectories`: listed, every session reads it without asking. That is
    `/`, `$HOME` or a folder above it, and the config dir or any folder in it, for both `$CLAUDE_CONFIG_DIR` and
    `~/.claude`: the default one keeps credentials and transcripts whatever the variable points at."""
    home = home_dir(env)
    configs = [config_dir(env), os.path.join(home, ".claude")]
    return too_broad(path, [home] + configs) or any(inside(path, c) for c in configs)


def installed_plugins(directory):
    """The `plugins` map of `<directory>/plugins/installed_plugins.json` (`<name>@<marketplace>` to a list of
    entries), or {} when the file is missing, unreadable or not that shape. `directory` is a Claude config dir."""
    data = load_json_object(os.path.join(directory, "plugins", "installed_plugins.json"))
    plugins = data.get("plugins") if data else None
    return plugins if isinstance(plugins, dict) else {}


def policy_path(env):
    """The personal orchestrator policy file."""
    return os.path.join(config_dir(env), POLICY_NAME)


def global_config_path(env):
    """Claude Code's global config file: $CLAUDE_CONFIG_DIR/.claude.json when that variable is set, else
    ~/.claude.json. Both readers of the legacy autoCompactEnabled key use this one rule."""
    return os.path.join(env.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~"), ".claude.json")


def global_autocompact(env):
    """(path, value) of the global config's autoCompactEnabled; value is None unless the key is a boolean."""
    path = global_config_path(env)
    data = load_json_object(path)
    value = data.get("autoCompactEnabled") if data is not None else None
    return path, value if isinstance(value, bool) else None


def load_json_object(path):
    """The JSON object in `path`, or None when it is unreadable, not JSON, or not an object."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def manifest_defaults(manifest_path):
    """{'soft': int, 'hard': int, 'enabled': bool} from userConfig defaults; missing keys are absent. None if unreadable."""
    data = load_json_object(manifest_path)
    if data is None:
        return None
    cfg = data.get("userConfig")
    if not isinstance(cfg, dict):
        return {}
    out = {}
    for name, key in (("seam_soft", "soft"), ("seam_hard", "hard")):
        value = _positive_int(cfg.get(name, {}).get("default") if isinstance(cfg.get(name), dict) else None)
        if value is not None:
            out[key] = value
    opt = cfg.get("seam_warn_enabled")
    if isinstance(opt, dict) and isinstance(opt.get("default"), bool):
        out["enabled"] = opt["default"]
    return out


def _positive_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if number > 0 else None


def _bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text == "false":
            return False
    return None


def thresholds(env, manifest_path):
    """(soft, hard, enabled). A value is None only when neither the env nor the manifest supplies it.

    `enabled` defaults to True when nothing says otherwise: the warning is on after a plain enable.
    """
    defaults = manifest_defaults(manifest_path) or {}
    soft = _positive_int(env.get(SOFT_VAR))
    hard = _positive_int(env.get(HARD_VAR))
    enabled = _bool(env.get(ENABLED_VAR))
    if soft is None:
        soft = defaults.get("soft")
    if hard is None:
        hard = defaults.get("hard")
    if enabled is None:
        enabled = defaults.get("enabled", True)
    return soft, hard, enabled


def prose_ask_enabled(env, manifest_path):
    """Whether the prose-ask check (the whole hook) is on: the option when set, else the manifest default, else on (an unreadable
    manifest must not silently turn a default-on check off)."""
    value = _bool(env.get(PROSE_ASK_VAR))
    if value is not None:
        return value
    cfg = (load_json_object(manifest_path) or {}).get("userConfig")
    opt = cfg.get("prose_ask_check") if isinstance(cfg, dict) else None
    default = opt.get("default") if isinstance(opt, dict) else None
    return default if isinstance(default, bool) else True


def autocompact_hold(env, manifest_path):
    """Whether the auto-compact hold is on: the option when it is set to a boolean, else the manifest default, else on
    (an unreadable manifest must not turn a default-on hold off). `hooks/gate.sh block` reads the same option in sh and
    treats only a `false` value as off, so the two agree on every value the shipped manifest can pair with."""
    value = _bool(env.get(HOLD_VAR))
    if value is not None:
        return value
    cfg = (load_json_object(manifest_path) or {}).get("userConfig")
    opt = cfg.get("autocompact_hold") if isinstance(cfg, dict) else None
    default = opt.get("default") if isinstance(opt, dict) else None
    return default if isinstance(default, bool) else True


def manifest_readable(manifest_path):
    return manifest_defaults(manifest_path) is not None


def managed_settings_path():
    if sys.platform == "darwin":
        return "/Library/Application Support/ClaudeCode/managed-settings.json"
    return "/etc/claude-code/managed-settings.json"


def file_identity(path):
    """What makes two spellings one file. An existing file is its inode, which a symlink, a hard link and a case
    variant on a case-insensitive volume all share. A file not created yet is its directory's inode and its casefolded
    name, so a spelling that would create it is caught too (a case-sensitive volume can only over-match, never miss).
    Anything else is its realpath."""
    real = os.path.realpath(path)
    try:
        st = os.stat(real)
        return ("file", st.st_dev, st.st_ino)
    except OSError:
        pass
    try:
        st = os.stat(os.path.dirname(real) or ".")
        return ("entry", st.st_dev, st.st_ino, os.path.basename(real).casefold())
    except OSError:
        return ("path", real)


def _truthy(value):
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")


def count_or_none(value):
    """`value` when it is an int (a bool is not), else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def autocompact_enabled(env, cwd=None, managed_path=None, legacy_path=None):
    """True (on), False (off) or None (cannot tell).

    Order: DISABLE_AUTO_COMPACT / DISABLE_COMPACT in the environment, then the `autoCompactEnabled` key in managed,
    project-local, project and user settings (first file that sets it wins), then the legacy `.claude.json` key.
    The caller's text may say auto-compact is off only when this returns False.
    """
    if _truthy(env.get("DISABLE_AUTO_COMPACT")) or _truthy(env.get("DISABLE_COMPACT")):
        return False
    cdir = config_dir(env)
    sources = []
    sources.append(managed_path if managed_path is not None else managed_settings_path())
    project = env.get("CLAUDE_PROJECT_DIR") or cwd
    if project:
        sources.append(os.path.join(project, ".claude", "settings.local.json"))
        sources.append(os.path.join(project, ".claude", "settings.json"))
    sources.append(os.path.join(cdir, "settings.json"))
    if legacy_path is None:
        legacy_path = global_config_path(env)
    sources.append(legacy_path)
    for path in sources:
        data = load_json_object(path)
        if data is not None and isinstance(data.get("autoCompactEnabled"), bool):
            return data["autoCompactEnabled"]
    return None


# The personal policy's bullet rule. It lives here, in a light module, because the footer count reads one policy key
# on every status-line render and must not import the settings writer; `settingsmerge` and `profilelines` use the same
# functions, so a spelling one reads is a spelling all read.

_POLICY_KEY = re.compile(r"^\s*[-*]\s+([^:]+?)\s*:")
_POLICY_LINE = re.compile(r"^\s*[-*]\s+([^:]+?)\s*:\s*(.*)$")
_BULLETISH = re.compile(r"^\s*([-*+]|\d+[.)])(\s|$)")


def policy_key(line):
    """The lower-cased key of a `- key: value` policy bullet (`*` also bullets), or None."""
    match = _POLICY_KEY.match(line)
    return match.group(1).strip().lower() if match else None


def policy_groups(lines):
    """[(key, [lines])]: a keyed bullet with the indented non-bullet lines that wrap it, or (None, [line]) for any
    other line (an indented bullet, keyed or not, starts its own group). A continuation belongs to the bullet above
    it, so the writer and the classifier treat a wrapped bullet as one unit."""
    groups = []
    for line in lines:
        key = policy_key(line)
        if (key is None and groups and groups[-1][0] is not None and line.strip()
                and line[:1] in (" ", "\t") and not _BULLETISH.match(line)):
            groups[-1][1].append(line)
        else:
            groups.append((key, [line]))
    return groups


def policy_values(text, keys=None):
    """{key: value} for every keyed bullet of a policy text (only `keys` when given): the value is the bullet's text
    after the colon with its wrapped continuation lines joined, stripped. The last bullet of a key wins."""
    values = {}
    for key, group in policy_groups((text or "").splitlines()):
        if key is None or (keys is not None and key not in keys):
            continue
        match = _POLICY_LINE.match(group[0])
        if match:
            values[key] = " ".join([match.group(2).strip()] + [ln.strip() for ln in group[1:]]).strip()
    return values
