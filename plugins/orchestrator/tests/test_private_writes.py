"""Every file or folder a plugin creates goes through its owner-only helper (`orchlib.private`, `privatefs`).

An AST walk over the plugins' runtime Python (`lib/`, `hooks/*.py` and the Python scripts in `bin/` of both plugins;
never the helpers themselves). A problem is:
  - `open(...)` with a literal mode containing `w`, `a`, `x` or `+`;
  - `Path.write_text` or `Path.write_bytes`;
  - any `os.makedirs`, whatever its mode: `makedirs(mode=)` sets the leaf only, so `makedirs(p, 0o700)` leaves every
    parent at the umask's default, which is the gap `make_dirs` closes;
  - `os.mkdir` whose mode is not `0o700`;
  - `os.open` with `O_CREAT` whose mode argument is absent or not `0o600`;
  - `os.open` with `O_CREAT` and neither `O_EXCL` nor a `NOFOLLOW` name in its flags: it writes through a symlink
    planted at the name (`O_CREAT | O_EXCL` fails on one);
  - a `.tmp.` name formatted with `os.getpid()` (a predictable temp name; `write_replace` uses `mkstemp`).

A deliberate plain writer goes in ALLOWED as `(file, function, reason)`; a row that excuses nothing fails, so it cannot
outlive the writer. Not caught: a write through a call the list does not name (`shutil.copyfile`, a shell command, a
subprocess redirect), a mode held in a variable, and the shell scripts (`orch-lane`, `gate.sh`), which are outside the walk.
"""
import ast
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_stdlib_only as stdlib_only  # module import, so unittest does not collect its classes twice

REPO = stdlib_only.REPO
PLUGINS = ("orchestrator", "orchestrator-paradev")
HELPERS = ("plugins/orchestrator/lib/orchlib/private.py", "plugins/orchestrator-paradev/lib/privatefs.py")
MIN_FILES = 60  # the scan must read a real tree: a wrong path filter fails here, not by passing on nothing

# (file, function, reason): a plain write the helper must not replace.
ALLOWED = [
    ("plugins/orchestrator/lib/orchlib/settingsmerge.py", "apply_edit",
     "the user's own settings folder keeps its mode, and the file keeps the mode it has"),
    # Files that were owner-only before the helper existed. Each builds a predictable `.tmp.<pid>` name, which is
    # harmless because the folder passed `safe_dir` first (owner-only, a symlink or foreign uid refused), so no other
    # uid can plant a file or link there. The open flags differ per site and are not the protection.
    ("plugins/orchestrator/lib/orchlib/activation.py", "watch",
     "folder: `os.mkdir(tmp, 0o700)` under a root that passed `safe_dir` (:160) before the name is built"),
    ("plugins/orchestrator/lib/orchlib/proseask.py", "_prune_locked",
     "temp file in the log folder that `prune_log` passed through `safe_dir` (:346) before this name is built"),
    ("plugins/orchestrator/lib/orchlib/proseask.py", "_write_pending",
     "O_TRUNC|NOFOLLOW 0600 temp file (no O_EXCL) in a folder both callers passed through `safe_dir` (:415, :369)"),
    ("plugins/orchestrator/lib/orchlib/sessionstate.py", "record",
     "0600 temp file in a folder that passed `safe_dir` (:279) before this name is built"),
    ("plugins/orchestrator/lib/orchlib/sessionstate.py", "drop_process",
     "O_TRUNC|NOFOLLOW 0600 temp file (no O_EXCL); it only rewrites a state file that `record` made in a folder it "
     "had passed through `safe_dir`"),
]


def in_scope(rel):
    if rel in HELPERS:
        return False
    parts = rel.split("/")
    if len(parts) < 4 or parts[0] != "plugins" or parts[1] not in PLUGINS:
        return False
    if parts[2] == "lib":
        return True
    if parts[2] == "hooks":
        return len(parts) == 4 and rel.endswith(".py")
    return parts[2] == "bin" and len(parts) == 4


def dotted(node):
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return base + "." + node.attr if base else None
    return node.id if isinstance(node, ast.Name) else None


def literal(node):
    return node.value if isinstance(node, ast.Constant) else None


def arg(call, index, name):
    if len(call.args) > index:
        return call.args[index]
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def has_name(node, wanted):
    return any((isinstance(n, ast.Attribute) and n.attr == wanted) or (isinstance(n, ast.Name) and n.id == wanted)
               for n in ast.walk(node))


def calls_getpid(node):
    return any(isinstance(n, ast.Call) and dotted(n.func) == "os.getpid" for n in ast.walk(node))


def reasons(node):
    """The problems one AST node is, as short phrases."""
    out = []
    if isinstance(node, ast.Call):
        name = dotted(node.func)
        if name == "open":
            mode = literal(arg(node, 1, "mode"))
            if isinstance(mode, str) and any(c in mode for c in "wax+"):
                out.append("open(..., %r) writes a file with the default mode" % mode)
        elif isinstance(node.func, ast.Attribute) and node.func.attr in ("write_text", "write_bytes"):
            out.append("%s writes a file with the default mode" % node.func.attr)
        elif name == "os.makedirs":
            out.append("os.makedirs creates parents with the default mode (use make_dirs)")
        elif name == "os.mkdir":
            if literal(arg(node, 1, "mode")) != 0o700:
                out.append("os.mkdir without mode 0o700")
        elif name == "os.open":
            flags = arg(node, 1, "flags")
            if flags is not None and has_name(flags, "O_CREAT") and literal(arg(node, 2, "mode")) != 0o600:
                out.append("os.open with O_CREAT and no 0o600 mode")
            if (flags is not None and has_name(flags, "O_CREAT") and not has_name(flags, "O_EXCL")
                    and not has_name(flags, "O_NOFOLLOW") and not has_name(flags, "NOFOLLOW")):
                out.append("os.open with O_CREAT follows a symlink at its name (add O_EXCL or NOFOLLOW)")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and isinstance(literal(node.left), str):
        if ".tmp." in node.left.value and calls_getpid(node.right):
            out.append("a predictable .tmp.<pid> name")
    if isinstance(node, ast.JoinedStr):
        if any(isinstance(v, ast.Constant) and ".tmp." in str(v.value) for v in node.values) and calls_getpid(node):
            out.append("a predictable .tmp.<pid> name")
    return out


class Walker(ast.NodeVisitor):
    def __init__(self):
        self.stack = []
        self.found = []  # (line, function, reason)

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def generic_visit(self, node):
        for why in reasons(node):
            self.found.append((getattr(node, "lineno", 0), self.stack[0] if self.stack else "<module>", why))
        super().generic_visit(node)


def scan(sources):
    """[(file, line, function, reason)] over {relpath: source text} for the files in scope."""
    out = []
    for rel, text in sorted(sources.items()):
        if not in_scope(rel):
            continue
        walker = Walker()
        walker.visit(ast.parse(text))
        out += [(rel, line, fn, why) for line, fn, why in walker.found]
    return out


def problems(sources, allowed=None):
    allowed = ALLOWED if allowed is None else allowed
    rows = {(f, fn) for f, fn, _ in allowed}
    found = scan(sources)
    hit = {(f, fn) for f, _, fn, _ in found}
    out = ["%s:%d %s: %s (use the helper, or list it in ALLOWED with a reason)" % (f, line, fn, why)
           for f, line, fn, why in found if (f, fn) not in rows]
    out += ["ALLOWED excuses nothing: %s %s" % row for row in sorted(rows - hit)]
    out += ["ALLOWED row without a reason: %s %s" % (f, fn) for f, fn, why in allowed if not why.strip()]
    return out


def repo_sources(root):
    sources = {}
    for rel in stdlib_only.list_files(root):
        if in_scope(rel):
            with open(os.path.join(root, rel), "rb") as fh:
                sources[rel] = fh.read().decode("utf-8")
    return sources


def one(text, rel="plugins/orchestrator/lib/orchlib/x.py", allowed=()):
    return problems({rel: text}, list(allowed))


class RealTreeTests(unittest.TestCase):
    def test_no_plain_writer_outside_the_helper(self):
        sources = repo_sources(REPO)
        self.assertGreaterEqual(len(sources), MIN_FILES, "the scan reached too few files: a path filter is wrong")
        self.assertEqual([], problems(sources))

    def test_the_scan_covers_both_plugins_bins_and_hooks(self):
        sources = repo_sources(REPO)
        for prefix in ("plugins/orchestrator/lib/", "plugins/orchestrator/hooks/", "plugins/orchestrator/bin/",
                       "plugins/orchestrator-paradev/lib/", "plugins/orchestrator-paradev/hooks/",
                       "plugins/orchestrator-paradev/bin/"):
            self.assertTrue(any(f.startswith(prefix) for f in sources), prefix)
        for helper in HELPERS:
            self.assertNotIn(helper, sources)


class PlantedTests(unittest.TestCase):
    def test_a_planted_open_w_fails(self):
        for mode in ("w", "a", "x", "r+", "wb"):
            with self.subTest(mode):
                self.assertEqual(1, len(one("def f(p):\n    open(p, %r)\n" % mode)))
        self.assertEqual(1, len(one("def f(p):\n    open(p, mode='w')\n")))
        self.assertEqual([], one("def f(p):\n    open(p)\n    open(p, 'r')\n    open(p, 'rb')\n"))

    def test_a_planted_write_text_fails(self):
        self.assertEqual(1, len(one("def f(p):\n    p.write_text('x')\n")))

    def test_a_planted_makedirs_without_mode_fails(self):
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.makedirs(p, exist_ok=True)\n")))

    def test_a_planted_makedirs_with_0o700_fails(self):
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.makedirs(p, 0o700, exist_ok=True)\n")))
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.makedirs(p, mode=0o700)\n")))

    def test_a_planted_mkdir_needs_0o700(self):
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.mkdir(p)\n")))
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.mkdir(p, 0o755)\n")))
        self.assertEqual([], one("import os\ndef f(p):\n    os.mkdir(p, 0o700)\n"))

    def test_a_planted_modeless_os_open_fails(self):
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)\n")))
        self.assertEqual(1, len(one("import os\ndef f(p):\n    os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)\n")))
        self.assertEqual([], one("import os\ndef f(p):\n    os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)\n"))
        self.assertEqual([], one("import os\ndef f(p):\n    os.open(p, os.O_RDONLY)\n"))

    def test_a_planted_os_open_that_follows_a_link_fails(self):
        planted = one("import os\ndef f(p):\n    os.open(p, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)\n")
        self.assertEqual(1, len(planted), planted)
        self.assertIn("follows a symlink", planted[0])
        both = one("import os\ndef f(p):\n    os.open(p, os.O_CREAT | os.O_WRONLY, 0o644)\n")
        self.assertEqual(2, len(both), both)  # no 0o600 and no NOFOLLOW: one line per reason
        for flags in ("os.O_CREAT | os.O_EXCL | os.O_WRONLY", "os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW",
                      "os.O_CREAT | os.O_WRONLY | private.NOFOLLOW", "os.O_CREAT | os.O_RDWR | NOFOLLOW"):
            with self.subTest(flags):
                self.assertEqual([], one("import os\ndef f(p):\n    os.open(p, %s, 0o600)\n" % flags))

    def test_a_planted_pid_temp_name_fails(self):
        self.assertEqual(1, len(one('import os\ndef f(p):\n    return "%s.tmp.%d" % (p, os.getpid())\n')))
        self.assertEqual(1, len(one('import os\ndef f(p):\n    return f"{p}.tmp.{os.getpid()}"\n')))
        self.assertEqual([], one('def f(p):\n    return "%s.tmp.%s" % (p, "x")\n'))

    def test_the_helper_call_passes(self):
        text = ("from orchlib import private\ndef f(p):\n    private.make_dirs(p)\n    private.write_new(p + '/a', b'')\n"
                "    private.write_replace(p + '/b', b'')\n    private.open_append(p + '/c')\n")
        self.assertEqual([], one(text))

    def test_an_allowed_row_excuses_its_function_and_a_stale_row_fails(self):
        text = "def f(p):\n    open(p, 'w')\n"
        row = ("plugins/orchestrator/lib/orchlib/x.py", "f", "a user-chosen output path")
        self.assertEqual([], one(text, allowed=[row]))
        stale = one("def f(p):\n    return p\n", allowed=[row])
        self.assertEqual(1, len(stale), stale)
        self.assertIn("excuses nothing", stale[0])
        blank = one(text, allowed=[("plugins/orchestrator/lib/orchlib/x.py", "f", " ")])
        self.assertEqual(1, len(blank), blank)

    def test_files_outside_the_scope_are_not_read(self):
        self.assertEqual([], one("def f(p):\n    open(p, 'w')\n", rel="plugins/orchestrator/tests/x.py"))
        self.assertEqual([], one("def f(p):\n    open(p, 'w')\n", rel=HELPERS[0]))
        self.assertEqual(1, len(one("def f(p):\n    open(p, 'w')\n", rel="plugins/orchestrator-paradev/bin/orch-x")))


if __name__ == "__main__":
    unittest.main()
