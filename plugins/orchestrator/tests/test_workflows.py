"""Checks on .github/workflows/*.yml (line-based; no YAML library) and on tools/ci-suites.sh.

The rules these hold are the repo's CI rules: every `uses:` pinned to a full commit SHA, every `container:` image
pinned by digest, no `pull_request_target`, no `workflow_run`, read-only top-level permissions, no secret or environment
outside the `release` job, `set -eu` in every `run:` step, and a PR's title or body never interpolated into a script. `tools/ci-suites.sh` must fail on a suite whose
exit is 0 but whose own pass line is missing or says a failure (a suite once shipped `1 failed` beside `EXIT=0`).
"""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from gitfix import GitCase, git
from test_release import release  # tools/release.py, loaded once, by the module that tests it

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
WORKFLOWS = os.path.join(REPO, ".github", "workflows")
CI = os.path.join(WORKFLOWS, "ci.yml")
PR_META = os.path.join(WORKFLOWS, "pr-meta.yml")
SUITES = os.path.join(REPO, "tools", "ci-suites.sh")
CLASSIFY = os.path.join(REPO, "tools", "ci-classify.py")
DEPENDABOT = os.path.join(REPO, ".github", "dependabot.yml")
# the heavy jobs a Markdown-only pull request skips; the Linux unit and lane jobs, leak and pr-meta always run
HEAVY_JOBS = ("unit-macos", "lane-macos", "acceptance")
# !cancelled() and not always(): a failed `changes` leaves docs_only empty, which is not 'true', so the heavy jobs run
DOCS_ONLY_IF = ("${{ !cancelled() && (github.event_name != 'pull_request' || "
                "needs.changes.outputs.docs_only != 'true') }}")
# a push to main, and not in a fork: a fork's own push has no App secret and would only fail
RELEASE_IF = "github.event_name == 'push' && github.ref == 'refs/heads/main' && !github.event.repository.fork"
# `release` also needs `plan` to have found a level to release
RELEASE_JOB_IF = RELEASE_IF + " && needs.plan.outputs.bump != ''"
# a push runs in its own group, so a release waiting for approval does not hold or cancel later runs on main
PUSH_GROUP = "ci-${{ github.event_name == 'push' && github.run_id || github.ref }}"


def read(path):
    with open(path) as fh:
        return fh.read().splitlines()


def workflow_files():
    # GitHub runs .yml and .yaml alike; test_only_yml_or_yaml_files_exist keeps anything else out of the folder
    return sorted(glob.glob(os.path.join(WORKFLOWS, "*.yml")) + glob.glob(os.path.join(WORKFLOWS, "*.yaml")))


# text an outsider controls: a PR's title, body or branch, a pushed commit's message
UNTRUSTED = (r"\$\{\{\s*github\.(event\.pull_request\.(title|body|head\.(ref|label))|head_ref|"
             r"event\.head_commit\.message|event\.commits)")


def strip_comment(value):
    return re.sub(r"\s+#.*$", "", value).strip()


def job_blocks(lines):
    """{job id: [lines]} for the top-level `jobs:` mapping (two-space-indented ids)."""
    jobs, current, in_jobs = {}, None, False
    for line in lines:
        if re.match(r"^jobs:\s*$", line):
            in_jobs, current = True, None
            continue
        if in_jobs and re.match(r"^\S", line):
            in_jobs, current = False, None
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                current = m.group(1)
                jobs[current] = []
            elif current is not None:
                jobs[current].append(line)
    return jobs


def dependabot_entries(lines):
    """The `updates:` entries of a dependabot.yml (line-parsed) as {key: value} dicts of their scalar keys: each entry
    starts at a `- package-ecosystem:` line."""
    entries = []
    for l in lines:
        m = re.match(r"^\s*(- )?(package-ecosystem|directory|interval|prefix):\s*(.*)$", l)
        if not m:
            continue
        if m.group(2) == "package-ecosystem":
            entries.append({})
        if entries:
            entries[-1][m.group(2)] = strip_comment(m.group(3)).strip("\"'")
    return entries


DEPENDABOT_WANT = [{"package-ecosystem": "github-actions", "directory": "/"},
                   {"package-ecosystem": "pip", "directory": "/tools"}]


def dependabot_problems(lines):
    """What is wrong with a dependabot.yml (line-parsed): it must update github-actions at `/` and pip at `/tools`,
    each monthly, with commits prefixed `ci`, the one prefix whose `ci(deps): ...` title `check-title` accepts as a
    non-releasing change."""
    entries = dependabot_entries(lines)
    problems = []
    if [{k: e.get(k) for k in ("package-ecosystem", "directory")} for e in entries] != DEPENDABOT_WANT:
        problems.append("updates: want %r, found %r" % (DEPENDABOT_WANT, entries))
    for e in entries:
        for key, want in (("interval", "monthly"), ("prefix", "ci")):
            if e.get(key) != want:
                problems.append("%s %s: want %r, found %r" % (e.get("package-ecosystem"), key, want, e.get(key)))
    # the parser's own messages say what is wrong; the exact-text check backstops every line it skipped
    return problems or dependabot_shape_problems(lines)


DEPENDABOT_TEXT = """version: 2
updates:
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: monthly
    groups:
      actions:
        patterns: ["*"]
    commit-message:
      prefix: ci
      include: scope
  - package-ecosystem: pip
    directory: /tools
    schedule:
      interval: monthly
    groups:
      lint-tools:
        patterns: ["*"]
    commit-message:
      prefix: ci
      include: scope""".splitlines()


def dependabot_shape_problems(lines):
    """The parser above skips a line it cannot read, so a config it misreads can pass it. This check reads nothing: the
    non-blank, non-comment lines must equal DEPENDABOT_TEXT, so any other key, quoting, flow style or duplicate is a
    problem. A deliberate edit of the config edits DEPENDABOT_TEXT in the same change."""
    kept = [(n, l.rstrip(" ")) for n, l in enumerate(lines, 1) if l.strip() and not l.lstrip().startswith("#")]
    if [l for _, l in kept] == DEPENDABOT_TEXT:
        return []
    differs = [n for (n, l), want in zip(kept, DEPENDABOT_TEXT) if l != want]
    at = differs[0] if differs else (kept[len(DEPENDABOT_TEXT)][0] if len(kept) > len(DEPENDABOT_TEXT) else len(lines))
    return ["dependabot.yml differs from the shape this test pins (edit DEPENDABOT_TEXT with the config): "
            "first difference at line %d" % at]


def container_pin_problems(lines, name):
    """Every `container:` value (a scalar, or the `image:` key under a mapping) must be an image pinned by digest."""
    pin = re.compile(r"^[\w./-]+(:[\w.-]+)?@sha256:[0-9a-f]{64}$")
    problems, in_mapping, count = [], False, 0
    for i, line in enumerate(lines, 1):
        m = re.match(r"^(\s*)container:\s*(.*)$", line)
        if m:
            value = strip_comment(re.sub(r"^#.*$", "", m.group(2)))
            if value:
                in_mapping = False
            else:
                in_mapping = len(m.group(1))
                continue
        elif in_mapping is not False:
            m = re.match(r"^(\s*)image:\s*(.*)$", line)
            if not m or len(m.group(1)) <= in_mapping:
                if line.strip() and len(line) - len(line.lstrip()) <= in_mapping:
                    in_mapping = False
                continue
            value = strip_comment(m.group(2))
            in_mapping = False
        else:
            continue
        count += 1
        if not pin.match(value.strip("\"'")):
            problems.append("%s:%d: container %r is not pinned by digest (name@sha256:<64 hex>)" % (name, i, value))
    return problems, count


class WorkflowRuleTests(unittest.TestCase):
    def test_there_are_workflows(self):
        self.assertTrue(os.path.isfile(CI), "no .github/workflows/ci.yml")

    def test_every_uses_is_pinned_to_a_full_sha(self):
        seen = 0
        for path in workflow_files():
            for n, line in enumerate(read(path), 1):
                m = re.match(r"^\s*-?\s*uses:\s*(.+)$", line)
                if not m:
                    continue
                seen += 1
                self.assertRegex(strip_comment(m.group(1)), r"^[\w./-]+@[0-9a-f]{40}$",
                                 "%s:%d is not pinned to a 40-hex SHA" % (os.path.basename(path), n))
        self.assertGreater(seen, 0, "no `uses:` line found: the pin check ran over nothing")

    def test_triggers_are_pull_request_and_push_only(self):
        for path in workflow_files():
            lines = read(path)
            idx = [i for i, l in enumerate(lines) if re.match(r"^on:\s*$", l)]
            self.assertEqual(len(idx), 1, "%s needs one block-form `on:`" % path)
            keys = set()
            for l in lines[idx[0] + 1:]:
                if re.match(r"^\S", l):
                    break
                m = re.match(r"^  ([a-z_]+):", l)
                if m:
                    keys.add(m.group(1))
            self.assertTrue(keys, path)
            self.assertLessEqual(keys, {"pull_request", "push"}, path)

    def test_no_pull_request_target_and_no_workflow_run(self):
        for path in workflow_files():
            text = "\n".join(l for l in read(path) if not l.lstrip().startswith("#"))
            self.assertNotIn("pull_request_target", text, path)
            self.assertNotIn("workflow_run", text, path)

    def test_top_level_permissions_read_only(self):
        for path in workflow_files():
            lines = read(path)
            idx = [i for i, l in enumerate(lines) if re.match(r"^permissions:\s*$", l)]
            self.assertEqual(len(idx), 1, "%s needs one top-level `permissions:` block" % path)
            block = []
            for l in lines[idx[0] + 1:]:
                if re.match(r"^\S", l):
                    break
                if l.strip():
                    block.append(l.strip())
            self.assertEqual(block, ["contents: read"], path)

    def test_only_yml_or_yaml_files_exist(self):
        for name in os.listdir(WORKFLOWS):
            self.assertRegex(name, r"\.ya?ml$", "unexpected file in .github/workflows: " + name)

    def test_dependabot_config_shape(self):
        self.assertTrue(os.path.isfile(DEPENDABOT), "no .github/dependabot.yml")
        self.assertEqual(dependabot_problems(read(DEPENDABOT)), [])
        # the title its prefix produces is one pr-meta accepts, and it releases nothing
        self.assertEqual(release.check_title("ci(deps): bump the actions group with 3 updates", ""), "nothing")

    def test_a_dependabot_config_with_another_prefix_is_reported(self):
        good = read(DEPENDABOT)
        for prefix in ("chore", "build"):
            planted = [re.sub(r"prefix: ci\b", "prefix: " + prefix, l) for l in good]
            self.assertEqual(len(dependabot_problems(planted)), 2, prefix)
        self.assertEqual(len(dependabot_problems([])), 1)

    def test_a_dependabot_config_without_pip_or_with_another_directory_is_reported(self):
        good = read(DEPENDABOT)
        cut = [i for i, l in enumerate(good) if "package-ecosystem: pip" in l][0]
        # the pip entry is the last one: dropping it, or pointing it elsewhere, must be caught
        self.assertEqual(len(dependabot_problems([l for l in good[:cut] if not l.lstrip().startswith("#")])), 1)
        moved = [l.replace("directory: /tools", "directory: /") for l in good]
        self.assertEqual(len(dependabot_problems(moved)), 1)

    def test_a_dependabot_config_the_line_parser_misreads_is_reported(self):
        good = read(DEPENDABOT)
        tail = ["    schedule:", "      interval: monthly", "    commit-message:", "      prefix: ci"]
        i = good.index("    directory: /tools")
        planted = {
            "quoted key with directories": ['  - "package-ecosystem": npm', '    directories: ["/"]'] + tail,
            "item starting with another key": ['  - directories: ["/"]', "    package-ecosystem: npm"] + tail,
            "flow item": ["  - {package-ecosystem: npm, directory: /, schedule: {interval: monthly}, "
                          "commit-message: {prefix: ci}}"],
            "directories in place of directory": ["  - package-ecosystem: npm", '    directories: ["/"]'] + tail,
            "a key given twice": ["  - package-ecosystem: npm", "    directory: /", "    directory: /x"] + tail,
        }
        self.assertEqual(dependabot_problems(good), [])
        for name, extra in planted.items():
            self.assertTrue(dependabot_problems(good + extra), name)
            self.assertTrue(dependabot_shape_problems(good + extra), name)
        # a key given twice inside a wanted entry, the first value the parser's last-wins read overwrites
        twice = good[:i] + ["    directory: /other"] + good[i:]
        self.assertTrue(dependabot_problems(twice), "duplicate before the real directory")
        self.assertTrue(dependabot_shape_problems(twice))
        twice = good[:i + 1] + ["    directory: /other"] + good[i + 1:]
        self.assertTrue(dependabot_problems(twice), "duplicate after the real directory")
        self.assertTrue(dependabot_shape_problems(twice))
        # a trailing no-break space is part of a YAML value, so it is not ignored like an ASCII space
        nbsp = [l + "\u00a0" if l == "      prefix: ci" else l for l in good]
        self.assertTrue(dependabot_problems(nbsp))
        self.assertEqual(dependabot_shape_problems([l + "  " for l in good]), [])
        # the message names the line of the file, comments and blank lines counted
        edited = [l.replace('patterns: ["*"]', 'patterns: ["x"]') if i == 19 else l for i, l in enumerate(good)]
        self.assertIn("at line 20", dependabot_shape_problems(edited)[0])

    def test_every_container_is_pinned_to_a_digest(self):
        seen = 0
        for path in workflow_files():
            problems, count = container_pin_problems(read(path), os.path.basename(path))
            self.assertEqual(problems, [])
            seen += count
        self.assertEqual(seen, 3, "the scan must see the three Linux jobs' containers, or it checked nothing")

    def test_a_tag_only_container_fails(self):
        problems, count = container_pin_problems(["    container: python:3.9-slim"], "x.yml")
        self.assertEqual((len(problems), count), (1, 1))

    def test_a_mapping_image_by_tag_fails(self):
        problems, count = container_pin_problems(["    container:", "      image: python:3.9-slim"], "x.yml")
        self.assertEqual((len(problems), count), (1, 1))

    def test_a_digest_pinned_container_passes(self):
        digest = "sha256:" + "0" * 64
        scalar = ["    container: python:3.9-slim@%s # 3.9-slim" % digest]
        mapping = ["    container:", "      image: python:3.9-slim@" + digest, "      options: --user 1000"]
        self.assertEqual(container_pin_problems(scalar, "x.yml"), ([], 1))
        self.assertEqual(container_pin_problems(mapping, "x.yml"), ([], 1))
        self.assertEqual(len(container_pin_problems(["    container: python@sha256:abc"], "x.yml")[0]), 1)
        # a comment after the key is not a value: the image: line under it is the one checked
        commented = ["    container: # needs git", "      image: python:3.9-slim"]
        self.assertEqual(container_pin_problems(commented, "x.yml")[1], 1)
        self.assertEqual(len(container_pin_problems(commented, "x.yml")[0]), 1)

    def test_write_appears_only_as_the_app_token_permission_in_the_release_job(self):
        for path in workflow_files():
            for n, l in enumerate(read(path), 1):
                if l.lstrip().startswith("#"):
                    continue
                code = strip_comment(l)
                if re.search(r"\bwrite(-all)?\b", code):
                    self.assertIn(code.strip(), ("permission-contents: write", "permission-workflows: write"),
                                  "%s:%d grants write" % (path, n))
        ci = job_blocks(read(CI))
        self.assertEqual(mint_problems(ci["release"]), [])

    def test_job_level_permissions_are_read_only(self):
        for path in workflow_files():
            for job, body in job_blocks(read(path)).items():
                for i, l in enumerate(body):
                    if re.match(r"^    permissions:\s*$", l):
                        block = []
                        for m in body[i + 1:]:
                            if re.match(r"^\s{0,4}\S", m):
                                break
                            block.append(m.strip())
                        self.assertEqual(block, ["contents: read"], "%s job %s" % (path, job))

    def test_every_checkout_drops_the_token_except_the_releases(self):
        """The release job's checkout keeps the App token for its push (it is minted for this run and expires); every
        other checkout, in every workflow, drops the token."""
        for path in workflow_files():
            lines = read(path)
            jobs = job_blocks(lines)
            release = set(id(l) for l in jobs.get("release", []))
            seen_keep = 0
            for i, l in enumerate(lines):
                if re.match(r"^\s*-?\s*uses:\s*actions/checkout@", l):
                    j = i + 1
                    while j < len(lines) and not re.match(r"^\s*-\s", lines[j]):
                        j += 1
                    window = "\n".join(lines[i + 1:j])
                    if id(l) in release:
                        seen_keep += 1
                        self.assertIn("persist-credentials: true", window, "%s:%d" % (path, i + 1))
                        self.assertIn("token: ${{ steps.app-token.outputs.token }}", window)
                    else:
                        self.assertIn("persist-credentials: false", window, "%s:%d" % (path, i + 1))
            if path == CI:
                self.assertEqual(seen_keep, 1, "the release job has exactly one checkout")

    def test_unit_linux_requires_the_linters_and_installs_them_with_hashes(self):
        # a dropped CI_REQUIRE_LINT or install step would make the lint suite skip, and every check would stay green
        job = "\n".join(job_blocks(read(CI))["unit-linux"])
        self.assertRegex(job, r'(?m)^\s+CI_REQUIRE_LINT:\s*"1"\s*(#.*)?$')
        self.assertRegex(job, r"pip install --require-hashes -r tools/lint-requirements\.txt")

    def test_lint_is_skipped_by_unit_macos_and_by_no_other_job(self):
        for job, lines in job_blocks(read(CI)).items():
            skipped = []
            for l in lines:
                m = re.match(r'^\s+CI_SUITES_SKIP:\s*"([^"]*)"', l)
                if m:
                    skipped = m.group(1).split()
            if job == "unit-macos":
                self.assertIn("lint", skipped, "lint runs on the Linux job only; unit-macos must say so")
            else:
                self.assertNotIn("lint", skipped, "%s skips the lint suite" % job)

    def test_ci_job_ids(self):
        jobs = job_blocks(read(CI))
        for job in ("unit-linux", "unit-macos", "lane-linux", "lane-macos", "leak", "acceptance"):
            self.assertIn(job, jobs)

    @staticmethod
    def env_of(job_lines):
        """{name: value} of every quoted `NAME: "value"` env line in a job."""
        out = {}
        for l in job_lines:
            m = re.match(r'^\s+([A-Z][A-Z_]+):\s*"([^"]*)"', l)
            if m:
                out[m.group(1)] = m.group(2)
        return out

    def test_lane_jobs_run_only_the_lane_suite_and_count_its_skips(self):
        jobs = job_blocks(read(CI))
        for job, skips in (("lane-linux", "2"), ("lane-macos", "1")):
            env = self.env_of(jobs[job])
            self.assertEqual(env.get("CI_SUITES_NAMES"), "lane", job)
            self.assertEqual(env.get("CI_REQUIRE_PY"), "3.9", job)
            self.assertEqual(env.get("CI_EXPECT_LANE_SKIPS"), skips, job)
            self.assertNotIn("CI_SUITES_SKIP", env, job)
            self.assertNotIn("CI_EXPECT_UNIT_SKIPS", env, job)

    def test_unit_jobs_skip_lane_and_keep_their_unit_skip_count(self):
        jobs = job_blocks(read(CI))
        for job in ("unit-linux", "unit-macos"):
            env = self.env_of(jobs[job])
            self.assertIn("lane", env.get("CI_SUITES_SKIP", "").split(), job)
            self.assertIn("CI_EXPECT_UNIT_SKIPS", env, job)
            self.assertNotIn("CI_EXPECT_LANE_SKIPS", env, job)
            self.assertNotIn("CI_SUITES_NAMES", env, job)

    def test_unit_and_lane_jobs_together_run_the_default_set_on_each_platform(self):
        with open(SUITES) as fh:
            text = fh.read()
        block = text.split("DEFAULT_SUITES='", 1)[1].split("'\n", 1)[0]
        default = set(l.split("|", 1)[0] for l in block.splitlines())
        jobs = job_blocks(read(CI))
        for plat, lint_elsewhere in (("linux", False), ("macos", True)):
            unit = self.env_of(jobs["unit-" + plat])
            lane = self.env_of(jobs["lane-" + plat])
            ran = default - set(unit.get("CI_SUITES_SKIP", "").split())
            ran |= set(lane["CI_SUITES_NAMES"].split())
            self.assertEqual(ran, default - ({"lint"} if lint_elsewhere else set()), plat)

    def test_lane_jobs_keep_the_setup_the_lane_suite_needs(self):
        jobs = job_blocks(read(CI))
        linux = "\n".join(jobs["lane-linux"])
        self.assertRegex(linux, r"(?m)^    container: python:3\.9-slim@sha256:[0-9a-f]{64} # 3\.9-slim\s*$")
        self.assertIn("apt-get install -y procps git", linux)
        self.assertIn('git config --global --add safe.directory "$GITHUB_WORKSPACE"', linux)
        macos = "\n".join(jobs["lane-macos"])
        self.assertRegex(macos, r"(?m)^    runs-on: macos-26\s*$")
        self.assertIn("actions/setup-python@", macos)
        for text in (linux, macos):
            self.assertRegex(text, r"(?m)^          fetch-depth: 0\s*$")
            self.assertNotIn("lint-requirements", text)

    def test_secrets_and_environment_only_under_release(self):
        for path in workflow_files():
            lines = read(path)
            jobs = job_blocks(lines)
            release = set(id(l) for l in jobs.get("release", []))
            hits = 0
            for l in lines:
                if l.lstrip().startswith("#"):
                    continue
                if re.search(r"\bsecrets\.|^\s*environment:", l):
                    hits += 1
                    self.assertIn(id(l), release, "%s: secret/environment outside the release job: %s" % (path, l))
            if "release" in jobs:
                body = [l for l in jobs["release"] if re.match(r"^    if:", l)]
                self.assertEqual([strip_comment(l.split("if:", 1)[1]) for l in body],
                                 [RELEASE_JOB_IF], path)

    def test_run_steps_start_with_set_eu(self):
        runs = 0
        for path in workflow_files():
            lines = read(path)
            for i, l in enumerate(lines):
                m = re.match(r"^(\s*)-?\s*run:\s*(.*)$", l)
                if not m:
                    continue
                runs += 1
                first = m.group(2).strip()
                if first in ("|", ">", "|-", ">-"):
                    j = i + 1
                    while j < len(lines) and not lines[j].strip():
                        j += 1
                    first = lines[j].strip()
                self.assertTrue(first.startswith("set -eu"), "%s:%d run step does not start with `set -eu`" % (path, i + 1))
        self.assertGreater(runs, 0)

    def test_pr_text_never_interpolated_in_run(self):
        for path in workflow_files():
            lines = read(path)
            in_run_indent = None
            for n, l in enumerate(lines, 1):
                m = re.match(r"^(\s*)-?\s*run:", l)
                if m:
                    in_run_indent = len(m.group(1))
                    if re.search(UNTRUSTED, l):
                        self.fail("%s:%d interpolates PR text in run" % (path, n))
                    continue
                if in_run_indent is not None:
                    if l.strip() and (len(l) - len(l.lstrip())) <= in_run_indent:
                        in_run_indent = None
                    elif re.search(UNTRUSTED, l):
                        self.fail("%s:%d interpolates PR text in run" % (path, n))


def block_after(lines, header, indent):
    """{key: value} of the mapping whose header line matches `header`: the `key: value` lines indented `indent` + 2."""
    for i, line in enumerate(lines):
        if re.match(header, line):
            out = {}
            for nxt in lines[i + 1:]:
                m = re.match(r"^ {%d}([a-z-]+):\s*(.*)$" % (indent + 2), nxt)
                if not m:
                    break
                out[m.group(1)] = strip_comment(m.group(2))
            return out
    raise AssertionError("no line matches %r" % header)


def step_blocks(job_lines):
    """The steps of a job, each a list of lines (a step starts at `      - `)."""
    steps, current = [], None
    for line in job_lines:
        if re.match(r"^      - ", line):
            current = [line]
            steps.append(current)
        elif current is not None and (line.startswith("        ") or not line.strip()):
            current.append(line)
        elif re.match(r"^\s{0,4}\S", line):
            current = None
    return steps


def needs_of(job_lines):
    for i, line in enumerate(job_lines):
        m = re.match(r"^    needs:\s*(.*)$", line)
        if m:
            value = strip_comment(m.group(1))
            if value.startswith("["):
                return sorted(x.strip() for x in value.strip("[]").split(",") if x.strip())
            out = []
            for nxt in job_lines[i + 1:]:
                mm = re.match(r"^      - (\S+)", nxt)
                if not mm:
                    break
                out.append(mm.group(1))
            return sorted(out)
    return None


def job_if(job_lines):
    return [strip_comment(l.split("if:", 1)[1]) for l in job_lines if re.match(r"^    if:", l)]


class FastPathTests(unittest.TestCase):
    """A Markdown-only pull request skips the macOS and acceptance jobs: the `changes` job decides, the heavy jobs read it."""

    def setUp(self):
        self.jobs = job_blocks(read(CI))
        self.assertIn("changes", self.jobs, "ci.yml has no `changes` job")
        self.changes = self.jobs["changes"]

    def classify_step(self):
        steps = [st for st in step_blocks(self.changes) if st[0].strip() == "- id: classify"]
        self.assertEqual(len(steps), 1, "`changes` needs exactly one step with id: classify")
        return steps[0]

    def test_the_heavy_jobs_wait_for_changes_and_carry_the_exact_condition(self):
        for job in HEAVY_JOBS:
            self.assertEqual(needs_of(self.jobs[job]), ["changes"], job)
            self.assertEqual(job_if(self.jobs[job]), [DOCS_ONLY_IF], job)

    def test_only_the_heavy_jobs_read_docs_only_and_the_linux_jobs_run_unconditionally(self):
        for job, lines in self.jobs.items():
            if job in HEAVY_JOBS or job == "changes":
                continue
            self.assertNotIn("docs_only", "\n".join(l for l in lines if not l.lstrip().startswith("#")),
                             "%s reads docs_only" % job)
        for job in ("changes", "unit-linux", "lane-linux", "leak"):
            self.assertEqual(job_if(self.jobs[job]), [], "%s must always run" % job)
            self.assertIsNone(needs_of(self.jobs[job]), "%s must not wait for another job" % job)

    def test_release_waits_for_changes_and_for_every_job(self):
        # on a push the heavy jobs are never skipped, so release's implicit success() still means every suite passed
        # `plan` waits for the same seven, and `release` for those and `plan`
        seven = sorted(["changes", "unit-linux", "unit-macos", "lane-linux", "lane-macos", "leak", "acceptance"])
        self.assertEqual(needs_of(self.jobs["plan"]), seven)
        self.assertEqual(needs_of(self.jobs["release"]), sorted(seven + ["plan"]))

    def test_changes_job_shape(self):
        text = "\n".join(self.changes)
        self.assertRegex(text, r"(?m)^    runs-on: ubuntu-latest\s*$")
        self.assertRegex(text, r"(?m)^    timeout-minutes: 5\s*$")
        self.assertNotIn("container:", text)
        self.assertNotIn("setup-python", text, "the runner's own python3 runs the script")
        self.assertRegex(text, r"(?m)^    outputs:\n      docs_only: \$\{\{ steps\.classify\.outputs\.docs_only \}\}\s*$")
        self.assertRegex(text, r"(?m)^          fetch-depth: 2\s*$")
        self.assertRegex(text, r"(?m)^          persist-credentials: false\s*$")
        self.assertEqual(len([l for l in self.changes if re.match(r"^\s*-?\s*run:", l)]), 1, "one run step")

    def test_the_classify_step_takes_its_inputs_only_from_env(self):
        step = self.classify_step()
        env = {}
        for l in step:
            m = re.match(r"^          ([A-Z_]+): (.*)$", l)
            if m:
                env[m.group(1)] = strip_comment(m.group(2))
        self.assertEqual(env, {"EVENT": "${{ github.event_name }}",
                               "BASE_REF": "${{ github.event.pull_request.base.ref }}",
                               "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
                               "HEAD_SHA": "${{ github.event.pull_request.head.sha }}"})
        self.assertNotIn("${{", step_script(step), "an expression inside the script is interpolated shell")

    def test_the_classify_step_writes_only_the_two_literal_outputs(self):
        script = step_script(self.classify_step())
        writes = sorted(l.strip() for l in script.splitlines() if "GITHUB_OUTPUT" in l)
        self.assertEqual(writes, ['*) echo "docs_only=false" >> "$GITHUB_OUTPUT" ;;',
                                  'true) echo "docs_only=true" >> "$GITHUB_OUTPUT" ;;'])

    def test_the_classify_step_keeps_its_guards(self):
        script = step_script(self.classify_step())
        self.assertIn("tools/ci-classify.py", script)
        self.assertIn("HEAD^2", script)
        self.assertIn('"$HEAD_SHA"', script)
        self.assertIn("HEAD^1 HEAD", script)
        self.assertIn("--name-only --no-renames", script, "the guard must see both sides of a rename")
        self.assertIn(r"^(\.github|tools)/", script)

    def test_no_job_runs_on_pull_request_target(self):
        # the same rule as test_no_pull_request_target_and_no_workflow_run, here because the fast path trusts the event
        self.assertNotIn("pull_request_target", "\n".join(l for l in read(CI) if not l.lstrip().startswith("#")))


class ClassifyStepTests(GitCase):
    """Runs the `changes` job's classify step script in a real repository holding a real merge commit."""

    def build(self, files, base_files=None, head_is_merge=True):
        """A repo whose HEAD merges a branch that changes `files` ({path: text}) into main. Returns (repo, head sha)."""
        repo = self.repo()
        for rel, text in (base_files or {}).items():
            self.write(repo, rel, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        git(repo, "checkout", "-q", "-b", "topic")
        for rel, text in files.items():
            self.write(repo, rel, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "topic")
        head = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "checkout", "-q", "main")
        self.write(repo, "main_moved.py", "1\n")  # a two-dot diff against main would list this
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "main moves")
        if head_is_merge:
            git(repo, "merge", "-q", "--no-ff", "-m", "merge", "topic")
        os.makedirs(os.path.join(repo, "tools"), exist_ok=True)
        if "tools/ci-classify.py" not in files:
            shutil.copy(CLASSIFY, os.path.join(repo, "tools", "ci-classify.py"))
        return repo, head

    def run_step(self, repo, head, **over):
        steps = step_blocks(job_blocks(read(CI))["changes"])
        step = [st for st in steps if st[0].strip() == "- id: classify"][0]
        out = os.path.join(self.tmp, "github-output")
        open(out, "w").close()
        env = dict(os.environ, EVENT="pull_request", BASE_REF="main", DEFAULT_BRANCH="main", HEAD_SHA=head,
                   GITHUB_OUTPUT=out, RUNNER_TEMP=self.tmp)
        env.update(over)
        p = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", step_script(step)], cwd=repo, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        with open(out) as fh:
            written = fh.read()
        return p.returncode, written, p.stdout

    def test_a_markdown_only_merge_is_docs_only(self):
        repo, head = self.build({"README.md": "y\n", "docs/new.md": "z\n"})
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=true\n"), log)

    def test_the_diff_is_what_the_merge_brings_not_what_main_changed_since(self):
        # main gained a .py after the branch point; the pull request itself only changes README.md
        repo, head = self.build({"README.md": "y\n"})
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=true\n"), log)

    def test_code_a_workflow_a_tool_or_a_plugin_file_is_not_docs_only(self):
        for rel in ("plugins/p/bin/x.py", "a.py", ".github/workflows/ci.yml", "tools/x.md", ".github/x.md", "plugins/p/R.md"):
            repo, head = self.build({"README.md": "y\n", rel: "q\n"})
            rc, written, log = self.run_step(repo, head)
            self.assertEqual((rc, written), (0, "docs_only=false\n"), rel + "\n" + log)
            shutil.rmtree(repo)

    def test_a_head_that_is_not_the_tested_pull_request_head_is_not_docs_only(self):
        repo, head = self.build({"README.md": "y\n"})
        rc, written, log = self.run_step(repo, "0" * 40)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)

    def test_a_commit_that_is_not_a_merge_is_not_docs_only(self):
        repo, head = self.build({"README.md": "y\n"}, head_is_merge=False)
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)

    def test_a_push_or_another_base_is_not_docs_only(self):
        repo, head = self.build({"README.md": "y\n"})
        for over in ({"EVENT": "push"}, {"BASE_REF": "feature"}, {"DEFAULT_BRANCH": "trunk"}):
            rc, written, log = self.run_step(repo, head, **over)
            self.assertEqual((rc, written), (0, "docs_only=false\n"), str(over) + "\n" + log)

    def test_a_pull_request_that_replaces_the_classifier_takes_the_full_path(self):
        # planted violation: the branch's own classifier says `true` for everything; only the guard can catch it
        repo, head = self.build({"README.md": "y\n", "tools/ci-classify.py": "print('true')\n"})
        self.assertIn("print('true')", open(os.path.join(repo, "tools", "ci-classify.py")).read())
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)
        self.assertIn("the change touches .github/ or tools/", log)

    def test_a_classifier_that_fails_writes_false(self):
        repo, head = self.build({"README.md": "y\n"})
        os.remove(os.path.join(repo, "tools", "ci-classify.py"))
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)


def mint_problems(release_lines):
    """What is wrong with the release job's App-token mint step (empty when it is right)."""
    steps = step_blocks(release_lines)
    mint = [st for st in steps if any("actions/create-github-app-token@" in l for l in st)]
    if len(mint) != 1:
        return ["the release job has %d mint steps, not 1" % len(mint)]
    text = "\n".join(mint[0])
    out = []
    if not re.search(r"uses: actions/create-github-app-token@[0-9a-f]{40}", text):
        out.append("the mint step is not pinned to a commit SHA")
    for want in ("client-id: ${{ vars.RELEASE_APP_CLIENT_ID }}", "private-key: ${{ secrets.RELEASE_APP_KEY }}",
                 "permission-contents: write", "permission-workflows: write", "id: app-token"):
        if want not in text:
            out.append("the mint step lacks %s" % want)
    return out


def release_gate_problems(jobs):
    """The `plan` / `release` wiring: plan waits for every other job but release, reads only, names no environment and
    outputs the bump; release waits for plan too and runs only for a bump."""
    out = []
    plan, release_job = jobs.get("plan"), jobs.get("release")
    if plan is None or release_job is None:
        return ["ci.yml needs both a plan and a release job"]
    others = sorted(j for j in jobs if j not in ("plan", "release"))
    if needs_of(plan) != others:
        out.append("plan needs %s, not every other job %s" % (needs_of(plan), others))
    if needs_of(release_job) != sorted(others + ["plan"]):
        out.append("release does not need every other job and plan")
    if job_if(plan) != [RELEASE_IF]:
        out.append("plan's if is %s" % job_if(plan))
    if job_if(release_job) != [RELEASE_JOB_IF]:
        out.append("release's if is %s" % job_if(release_job))
    ptext = "\n".join(plan)
    if not re.search(r"(?m)^    permissions:\n      contents: read\n(?!      )", ptext):
        out.append("plan's permissions are not exactly contents: read")
    if re.search(r"(?m)^\s+environment:|secrets\.", ptext):
        out.append("plan names an environment or a secret")
    if not re.search(r"(?m)^    outputs:\n      bump: \$\{\{ steps\.bump\.outputs\.bump \}\}\s*$", ptext):
        out.append("plan does not output bump from its bump step")
    if not any("tools/release.py bump" in l for l in plan):
        out.append("plan does not run tools/release.py bump")
    return out


def concurrency_problems(lines, release_lines):
    out = []
    top = block_after(lines, r"^concurrency:\s*$", 0)
    if top != {"group": PUSH_GROUP, "cancel-in-progress": "${{ github.event_name == 'pull_request' }}"}:
        out.append("workflow concurrency is %s" % top)
    job = block_after(release_lines, r"^    concurrency:\s*$", 4)
    if job != {"group": "release", "cancel-in-progress": "false"}:
        out.append("release concurrency is %s" % job)
    return out


class ReleaseJobTests(unittest.TestCase):
    def setUp(self):
        self.jobs = job_blocks(read(CI))
        self.assertIn("release", self.jobs, "ci.yml has no release job")
        self.release = self.jobs["release"]

    def test_needs_every_other_job(self):
        self.assertEqual(needs_of(self.release), sorted(j for j in self.jobs if j != "release"))

    def test_plan_and_release_are_wired_to_each_other(self):
        self.assertEqual(release_gate_problems(self.jobs), [])

    def test_planted_violations_of_the_plan_and_release_wiring_are_caught(self):
        def with_job(job, old, new):
            jobs = {k: list(v) for k, v in self.jobs.items()}
            joined = "\n".join(jobs[job])
            self.assertIn(old, joined)
            jobs[job] = joined.replace(old, new).split("\n")
            return jobs
        plants = [
            (with_job("release", " && needs.plan.outputs.bump != ''", ""), "release's if"),
            (with_job("release", ", plan]", "]"), "release does not need"),
            (with_job("plan", "    needs: [changes, unit-linux, unit-macos, lane-linux, lane-macos, leak, acceptance]",
                      "    needs: [changes]"), "plan needs"),
            (with_job("plan", "      contents: read", "      contents: read\n      pull-requests: write"), "plan's permissions"),
            (with_job("plan", "    runs-on: ubuntu-latest", "    runs-on: ubuntu-latest\n    environment: release"), "environment"),
            (with_job("plan", "steps.bump.outputs.bump", "steps.x.outputs.bump"), "does not output bump"),
            (with_job("plan", "release.py bump", "release.py plan"), "does not run"),
        ]
        for jobs, fragment in plants:
            problems = release_gate_problems(jobs)
            self.assertTrue(any(fragment in p for p in problems), "%s not caught: %s" % (fragment, problems))

    def test_runs_only_for_a_push_to_main_with_a_bump(self):
        self.assertEqual(job_if(self.release), [RELEASE_JOB_IF])
        self.assertEqual(job_if(self.jobs["plan"]), [RELEASE_IF])

    def test_environment_release_and_serial_concurrency(self):
        text = "\n".join(self.release)
        self.assertRegex(text, r"(?m)^    environment: release\s*(#.*)?$")
        self.assertRegex(text, r"(?m)^    concurrency:\n      group: release\n      cancel-in-progress: false\b")

    def test_job_token_is_read_only(self):
        text = "\n".join(self.release)
        self.assertRegex(text, r"(?m)^    permissions:\n      contents: read\s*$")

    def test_app_token_step(self):
        self.assertEqual(mint_problems(self.release), [])

    def test_planted_mint_step_violations_are_caught(self):
        text = "\n".join(self.release)
        for old, new, fragment in (("          permission-workflows: write\n", "", "permission-workflows: write"),
                                   ("          permission-contents: write\n", "", "permission-contents: write"),
                                   ("create-github-app-token@f418", "create-github-app-token@v3", "not pinned")):
            self.assertIn(old, text)
            problems = mint_problems(text.replace(old, new).split("\n"))
            self.assertTrue(any(fragment in p for p in problems), "%s not caught: %s" % (fragment, problems))

    def test_the_release_step_gets_the_dry_run_variable_through_env(self):
        steps = step_blocks(self.release)
        run = [st for st in steps if any("tools/release.py run" in l for l in st)]
        self.assertEqual(len(run), 1)
        text = "\n".join(run[0])
        self.assertRegex(text, r"(?m)^        env:\n(?:          .*\n)*?          RELEASE_DRY_RUN: \$\{\{ vars\.RELEASE_DRY_RUN \}\}")

    def test_github_release_uses_verify_tag_and_is_unconditional_within_the_job(self):
        text = "\n".join(self.release)
        self.assertIn("gh release create", text)
        self.assertIn("--verify-tag", text)
        steps = step_blocks(self.release)
        gh = [st for st in steps if any("gh release create" in l for l in st)]
        self.assertEqual(len(gh), 1)
        self.assertFalse([l for l in gh[0] if re.match(r"^        if:", l)], "the Release step is idempotent, not conditional")

    def test_the_concurrency_blocks_have_the_keys_and_values_the_release_relies_on(self):
        """Workflow-level: a push runs in its own group (the run id), so a release waiting for approval does not hold or
        cancel later main runs; a pull request has one group per ref and cancels. Release job: one serial group that
        never cancels a running release."""
        self.assertEqual(concurrency_problems(read(CI), self.release), [])

    def test_planted_concurrency_violations_are_caught(self):
        lines = read(CI)
        shared = [l.replace(PUSH_GROUP, "ci-${{ github.ref }}") for l in lines]
        self.assertNotEqual(shared, lines)
        self.assertTrue(concurrency_problems(shared, self.release))
        self.assertTrue(concurrency_problems(lines, [l.replace("cancel-in-progress: false", "cancel-in-progress: true")
                                                       for l in self.release]))


def step_script(step):
    """The shell text of a step's `run: |` block, dedented."""
    out, grab = [], False
    for line in step:
        if re.match(r"^        run: \|\s*$", line):
            grab = True
        elif grab:
            out.append(line[10:] if line.startswith("          ") else line.strip())
    return "\n".join(out) + "\n"


class GithubReleaseStepTests(unittest.TestCase):
    """Runs the release job's `GitHub Release` step script against a fake `gh` and a fake tools/release.py."""

    FAKE_GH = """#!/bin/sh
echo "gh $*" >> "$FAKE_LOG"
case "$1 $2" in
  "release view")
    case "$FAKE_VIEW" in
      found) echo "title: v1.0.1"; exit 0;;
      notfound) echo "release not found" >&2; exit 1;;
      *) echo "HTTP 401: Bad credentials" >&2; exit 1;;
    esac;;
  "release create")
    case "$FAKE_CREATE" in
      ok) exit 0;;
      exists) printf 'HTTP 422: Validation Failed\\nRelease.tag_name already exists\\n' >&2; exit 1;;
      *) echo "HTTP 500: server error" >&2; exit 1;;
    esac;;
esac
exit 3
"""
    FAKE_RELEASE_PY = """import sys
if sys.argv[1] == "latest-tag":
    print("v1.0.1")
elif sys.argv[1] == "release-notes":
    open(sys.argv[sys.argv.index("--out") + 1], "w").write("notes\\n")
"""

    def run_step(self, view, create="ok"):
        steps = step_blocks(job_blocks(read(CI))["release"])
        step = [st for st in steps if any("gh release create" in l for l in st)][0]
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bin"))
            os.makedirs(os.path.join(tmp, "tools"))
            gh = os.path.join(tmp, "bin", "gh")
            with open(gh, "w") as fh:
                fh.write(self.FAKE_GH)
            os.chmod(gh, 0o755)
            with open(os.path.join(tmp, "tools", "release.py"), "w") as fh:
                fh.write(self.FAKE_RELEASE_PY)
            with open(os.path.join(tmp, "step.sh"), "w") as fh:
                fh.write(step_script(step))
            log = os.path.join(tmp, "calls.log")
            open(log, "w").close()
            env = dict(os.environ, PATH=os.path.join(tmp, "bin") + os.pathsep + os.environ["PATH"], FAKE_LOG=log,
                       FAKE_VIEW=view, FAKE_CREATE=create, RUNNER_TEMP=tmp, RELEASE_DRY_RUN="", GH_TOKEN="t",
                       GH_REPO="o/r")
            p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "step.sh"], cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            with open(log) as fh:
                calls = fh.read()
        return p.returncode, p.stdout, calls

    def test_an_existing_release_is_left_alone(self):
        rc, out, calls = self.run_step("found")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("release create", calls)

    def test_a_missing_release_is_created(self):
        rc, out, calls = self.run_step("notfound")
        self.assertEqual(rc, 0, out)
        self.assertIn("release create v1.0.1", calls)

    def test_a_view_failure_that_is_not_not_found_fails_the_step_and_creates_nothing(self):
        rc, out, calls = self.run_step("error")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("Bad credentials", out)
        self.assertNotIn("release create", calls)

    def test_a_create_that_finds_the_release_already_there_passes(self):
        rc, out, calls = self.run_step("notfound", "exists")
        self.assertEqual(rc, 0, out)
        self.assertIn("release create", calls)

    def test_any_other_create_failure_fails_the_step(self):
        rc, out, calls = self.run_step("notfound", "error")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("server error", out)


class PrMetaTests(unittest.TestCase):
    def test_trigger_types_and_job_id(self):
        lines = read(PR_META)
        text = "\n".join(lines)
        self.assertRegex(text, r"(?m)^on:\n  pull_request:\n    types: \[opened, edited, synchronize, reopened\]\s*$")
        self.assertIn("pr-meta", job_blocks(lines))

    def test_no_secret_and_title_and_body_only_through_env(self):
        lines = read(PR_META)
        code = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
        self.assertNotIn("secrets.", code)
        self.assertNotIn("environment:", code)
        self.assertIn("PR_TITLE: ${{ github.event.pull_request.title }}", code)
        self.assertIn("PR_BODY: ${{ github.event.pull_request.body }}", code)
        self.assertIn("release.py check-title", code)
        self.assertIn("tools/leak-check.sh --message", code)
        self.assertIn("GITHUB_STEP_SUMMARY", code)

    def test_it_fails_a_pull_request_that_hand_edits_a_version_or_a_changelog_heading(self):
        lines = read(PR_META)
        code = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
        # the checkout is the merge commit of the pull request into its base: two commits deep, so HEAD^1 (the base tip)
        # is there, and the diff from it is exactly the pull request's change
        self.assertRegex(code, r"(?m)^          fetch-depth: 2\s*$")
        self.assertIn("tools/release.py check-hand-release --base HEAD^1", code)
        # the leak check on the message runs first, so one failing run reports both problems' first
        self.assertLess(code.index("tools/leak-check.sh --message"), code.index("check-hand-release"))

    def test_it_does_not_check_out_the_pull_requests_code_with_credentials(self):
        lines = read(PR_META)
        for i, l in enumerate(lines):
            if "actions/checkout@" in l:
                self.assertIn("persist-credentials: false", "\n".join(lines[i:i + 6]))


class ClassifyTests(unittest.TestCase):
    """tools/ci-classify.py: `true` only for a pull request into the default branch that changes nothing but plain
    Markdown files at the top level or under docs/. Stdout is that one word; everything else is fail-closed `false`."""

    def raw(self, *records):
        """`git diff --raw -z --no-renames` output: each record is (old mode, new mode, status, path)."""
        return "".join(":%s %s %s %s %s\0%s\0" % (o, n, "a" * 7, "b" * 7, st, path) for o, n, st, path in records).encode()

    def classify(self, raw, base="main", default="main", event="pull_request"):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "raw")
            with open(path, "wb") as fh:
                fh.write(raw)
            p = subprocess.run(["python3", "-B", CLASSIFY, path, base, default, event], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(p.stdout, ("true\n", "false\n"), "stdout is exactly one word")
        self.assertTrue(p.stderr.strip(), "the reason goes to stderr")
        return p.stdout.strip() == "true"

    def mod(self, path, status="M", old="100644", new="100644"):
        return self.raw((old, new, status, path))

    def test_markdown_at_the_top_level_or_under_docs_is_docs_only(self):
        for path in ("README.md", "docs/x.md", "docs/a/b.md"):
            self.assertTrue(self.classify(self.mod(path)), path)

    def test_several_paths_all_have_to_qualify(self):
        self.assertTrue(self.classify(self.raw(("100644", "100644", "M", "README.md"),
                                               ("000000", "100644", "A", "docs/new.md"))))
        self.assertFalse(self.classify(self.raw(("100644", "100644", "M", "README.md"),
                                                ("100644", "100644", "M", "tools/x.py"))))

    def test_a_deleted_top_level_markdown_file_is_docs_only(self):
        self.assertTrue(self.classify(self.mod("OLD.md", "D", "100644", "000000")))

    def test_anything_else_is_not(self):
        for path in ("plugins/orchestrator/README.md", "plugins/x.md", "Plugins/x.md", ".github/x.md", "docs/x.py",
                     "docs/x.MD", "x.MD", "docs", "docsx/a.md", "a/docs/b.md", "tools/ci.py", "x.md.py"):
            self.assertFalse(self.classify(self.mod(path)), path)

    def test_a_rename_out_of_markdown_is_not_docs_only(self):
        # --no-renames lists the delete and the add; the add is a .py
        self.assertFalse(self.classify(self.raw(("100644", "000000", "D", "NOTES.md"),
                                                ("000000", "100644", "A", "notes.py"))))
        # a rename record (two paths, an R status) is a shape this classifier does not read
        raw = ":100644 100644 aaaaaaa bbbbbbb R100\0NOTES.md\0NEW.md\0".encode()
        self.assertFalse(self.classify(raw))

    def test_an_empty_change_list_is_not_docs_only(self):
        self.assertFalse(self.classify(b""))

    def test_a_symlink_a_gitlink_or_an_exec_bit_is_not_docs_only(self):
        self.assertFalse(self.classify(self.mod("link.md", "A", "000000", "120000")))
        self.assertFalse(self.classify(self.mod("sub.md", "A", "000000", "160000")))
        self.assertFalse(self.classify(self.mod("run.md", "M", "100644", "100755")))
        self.assertFalse(self.classify(self.mod("run.md", "M", "100755", "100644")))
        self.assertFalse(self.classify(self.mod("link.md", "T", "100644", "120000")))

    def test_only_a_pull_request_into_the_default_branch_is_docs_only(self):
        raw = self.mod("README.md")
        self.assertFalse(self.classify(raw, base="feature"))
        self.assertFalse(self.classify(raw, base=""))
        self.assertFalse(self.classify(raw, default=""))
        self.assertFalse(self.classify(raw, event="push"))
        self.assertFalse(self.classify(raw, event=""))

    def test_a_path_cannot_forge_an_output_line(self):
        # a qualifying top-level .md whose name holds a newline and a forged output line
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "raw")
            with open(path, "wb") as fh:
                fh.write(self.mod("docs_only=false\nx.md"))
            p = subprocess.run(["python3", "-B", CLASSIFY, path, "main", "main", "pull_request"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(p.stdout, "true\n")
        self.assertFalse([l for l in p.stderr.splitlines() if l.startswith("docs_only")], p.stderr)
        self.assertIn(r"docs_only=false\nx.md", p.stderr, "the path is repr-escaped")

    def test_malformed_input_is_false(self):
        for raw in (b"garbage", b"README.md\0", ":100644 100644 aaaaaaa bbbbbbb M\0".encode(),
                    ":100644 100644 aaaaaaa bbbbbbb M\0README.md".encode(), b"\xff\xfe\0", b"\0"):
            self.assertFalse(self.classify(raw), raw)

    def test_a_wrong_argument_count_or_a_missing_file_is_one_line_and_exit_2(self):
        for argv in ([], ["only-one"], ["/no/such/file", "main", "main", "pull_request"]):
            p = subprocess.run(["python3", "-B", CLASSIFY] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True)
            self.assertEqual(p.returncode, 2, argv)
            self.assertEqual(p.stdout, "")
            self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)


class CiSuitesTests(unittest.TestCase):
    def run_suites(self, only, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
        env.update(CI_SUITES_ONLY=only, **extra)
        p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        return p.returncode, p.stdout

    def test_ci_suites_fails_on_a_failed_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 1 failed"')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_prints_the_log_of_a_failed_suite(self):
        rc, out = self.run_suites('fake|^ok$|echo PLANTED-REASON-LINE; exit 1')
        self.assertEqual(rc, 1, out)
        self.assertIn("PLANTED-REASON-LINE", out)

    def test_ci_suites_passes_a_good_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 0 failed"')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: fake ok")

    def test_ci_suites_fails_a_zero_count_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "0 checks, 0 failed"')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_fails_on_a_nonzero_exit_with_a_good_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 0 failed"; exit 1')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_skip_names_a_suite_and_runs_the_rest(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope', CI_SUITES_SKIP="b")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: b skipped")

    def test_ci_suites_names_runs_only_the_named_suite(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope', CI_SUITES_NAMES="a")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertNotIn("suite: b", out)

    def test_ci_suites_names_rejects_an_unknown_name_before_running_anything(self):
        rc, out = self.run_suites('a|^ok$|echo PLANTED-RAN\nb|^ok$|echo ok', CI_SUITES_NAMES="a typo")
        self.assertEqual(rc, 2, out)
        self.assertIn("typo", out)
        self.assertNotIn("suite: a", out)
        self.assertNotIn("PLANTED-RAN", out)

    def test_ci_suites_names_matches_a_name_exactly_not_as_a_pattern(self):
        for name in ("l.ne", "*", "[a", "lan"):
            rc, out = self.run_suites('lane|^ok$|echo PLANTED-RAN', CI_SUITES_NAMES=name)
            self.assertEqual(rc, 2, name + "\n" + out)
            self.assertNotIn("PLANTED-RAN", out)

    def test_ci_suites_names_and_skip_combine(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope\nc|^ok$|echo nope', CI_SUITES_NAMES="a b",
                                  CI_SUITES_SKIP="b")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b skipped")
        self.assertNotIn("suite: c", out)

    def test_ci_suites_empty_names_runs_every_suite(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo ok', CI_SUITES_NAMES="")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b ok")

    def test_ci_suites_names_does_not_reach_a_nested_run(self):
        # the unit suite runs these tests inside a run that may hold CI_SUITES_NAMES: the filter is the outer run's alone
        nested = ('outer|^ok$|CI_SUITES_ONLY="inner|^ok$|echo ok" sh %s | grep -q "suite: inner ok" && echo ok || echo no'
                  % SUITES)
        rc, out = self.run_suites(nested, CI_SUITES_NAMES="outer")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: outer ok")

    def test_ci_suites_a_suite_that_reads_stdin_does_not_eat_the_list(self):
        rc, out = self.run_suites('a|^ok$|cat >/dev/null; echo ok\nb|^ok$|echo nope')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b FAIL")

    def test_ci_suites_default_set_runs_every_named_suite(self):
        with open(SUITES) as fh:
            text = fh.read()
        for name in ("unit", "lane", "prereqs", "leak-check-tests", "section-refs", "lint", "lint-tests"):
            self.assertRegex(text, r"(\n|')%s\|" % name)

    def lint_entry(self, command):
        """The real `lint` suite entry (its pass-line ERE read from ci-suites.sh) with the command swapped for a fake."""
        with open(SUITES) as fh:
            m = re.search(r"(?m)^(?:DEFAULT_SUITES=')?lint\|(.*)\|sh tools/lint\.sh'?$", fh.read())
        self.assertTrue(m, "no lint suite in ci-suites.sh")
        return "lint|%s|%s" % (m.group(1), command)

    def test_ci_suites_lint_skip_is_printed_as_a_skip_not_an_ok(self):
        rc, out = self.run_suites(self.lint_entry('echo "lint: skipped (ruff not installed)"'))
        self.assertEqual(rc, 0, out)
        self.assertIn("suite: lint skipped (ruff not installed)", out)
        self.assertNotIn("suite: lint ok", out)

    def test_ci_suites_lint_skip_fails_when_the_linters_are_required(self):
        rc, out = self.run_suites(self.lint_entry('echo "lint: skipped (ruff not installed)"'), CI_REQUIRE_LINT="1")
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: lint FAIL \(CI_REQUIRE_LINT is set")

    def test_ci_suites_lint_ok_passes_when_the_linters_are_required(self):
        rc, out = self.run_suites(self.lint_entry('echo "lint: ok (3 python files, 1 shell files)"'), CI_REQUIRE_LINT="1")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: lint ok")

    def test_ci_suites_lint_that_linted_nothing_fails(self):
        for line in ("lint: ok (0 python files, 0 shell files)", "lint: ok (3 python files, 0 shell files)",
                     "lint: FAIL (ruff exit 1)"):
            rc, out = self.run_suites(self.lint_entry('echo "%s"' % line))
            self.assertEqual(rc, 1, line + "\n" + out)
            self.assertRegex(out, r"suite: lint FAIL")

    def test_ci_suites_an_alternation_in_a_pass_line_is_written_or(self):
        rc, out = self.run_suites('fake|^(a<OR>b)$|echo b')
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites('fake|^(a<OR>b)$|echo c')
        self.assertEqual(rc, 1, out)

    def test_ci_suites_nested_run_does_not_clobber_the_outer_list(self):
        # the unit suite runs these tests while an outer ci-suites.sh holds CI_SUITES_LOGDIR: the log dir is shared
        with tempfile.TemporaryDirectory() as logs:
            env = dict(os.environ, CI_SUITES_LOGDIR=logs, CI_SUITES_ONLY='inner|^ok$|echo ok')
            subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            outer = ('outer1|^ok$|CI_SUITES_LOGDIR=%s CI_SUITES_ONLY="inner|^ok$|echo ok" sh %s >/dev/null; echo ok\n'
                     'outer2|^ok$|echo ok' % (logs, SUITES))
            env["CI_SUITES_ONLY"] = outer
            p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertRegex(p.stdout, r"suite: outer2 ok")

    def test_ci_suites_fails_when_the_suite_list_cannot_be_made(self):
        # a mktemp that fails (full or missing temp storage): the run must not pass over zero suites
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as shim:
            fake = os.path.join(shim, "mktemp")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\nexit 1\n")
            os.chmod(fake, 0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
            env.update(CI_SUITES_LOGDIR=logs, CI_SUITES_ONLY="a|^ok$|echo ok", PATH=shim + os.pathsep + os.environ["PATH"])
            p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("suite: a ok", p.stdout)

    def test_ci_suites_fails_when_no_suite_ran(self):
        rc, out = self.run_suites("")
        self.assertNotEqual(rc, 0, out)
        rc, out = self.run_suites("a|^ok$|echo ok", CI_SUITES_SKIP="a")
        self.assertNotEqual(rc, 0, out)

    def test_ci_suites_unit_checks_floor_ran_line_and_skip_count(self):
        unit = "unit|^OK( \\([a-z0-9=, ]+\\))?$|printf 'Ran 20 tests in 1s\\n\\nOK (skipped=2, expected failures=1)\\n'"
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="10", CI_EXPECT_UNIT_SKIPS="2")
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="10", CI_EXPECT_UNIT_SKIPS="0")
        self.assertEqual(rc, 1, out)
        self.assertIn("skipped 2 unit tests, expected 0", out)
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="21")
        self.assertEqual(rc, 1, out)
        self.assertIn("below the floor", out)
        rc, out = self.run_suites("unit|^OK$|echo OK")
        self.assertEqual(rc, 1, out)
        self.assertIn("no 'Ran <n> tests' line", out)

    def test_ci_suites_lane_skip_count(self):
        lane = "lane|^test_lane: [1-9][0-9]* checks, 0 failed, [0-9]+ skipped$|echo 'test_lane: 9 checks, 0 failed, 3 skipped'"
        rc, out = self.run_suites(lane, CI_EXPECT_LANE_SKIPS="3")
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites(lane, CI_EXPECT_LANE_SKIPS="2")
        self.assertEqual(rc, 1, out)
        self.assertIn("lane skipped 3 checks, expected 2", out)

    def test_ci_suites_require_py_mismatch_fails(self):
        rc, out = self.run_suites("a|^ok$|echo ok", CI_REQUIRE_PY="2.7")
        self.assertEqual(rc, 1, out)
        self.assertNotIn("suite: a ok", out)

    def test_ci_suites_one_bad_suite_fails_the_run(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b FAIL")


if __name__ == "__main__":
    unittest.main()
