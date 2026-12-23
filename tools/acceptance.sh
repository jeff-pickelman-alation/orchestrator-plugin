#!/bin/sh
# Automated acceptance for the marketplace: a git-based install into an isolated Claude Code config dir, the commands
# that install puts on PATH, the manifest validate gate, the check that every § reference resolves, and (when the config dir is logged in) a real headless
# session showing the seam warning fire, stay off when switched off, and what reaches the Bash tool's environment. That
# session is unmarked, so the checks set seam_all_sessions to open the hook's gate (README, options table).
# It never touches your own config: --config-dir is required and must not be ~/.claude.
#
# Usage: tools/acceptance.sh --config-dir <dir> [--skip-session] [--suites] [--out <file>]
#   --config-dir DIR  an isolated CLAUDE_CONFIG_DIR, logged in once by hand (a copy of a logged-in dir is NOT logged in)
#   --skip-session    skip the checks that run a real `claude -p` session (they need a login and spend usage)
#   --suites          also run the suites of tools/ci-suites.sh (the lane suite excepted) and the leak check on this machine
#   --out FILE        also write the report to FILE
# Exit: 0 when every check that ran passed (skips are listed, never counted as passes); 1 when any failed; 2 on bad use.
# What the isolated dir holds is restored: the script uninstalls what it installed, removes its marketplace, and checks
# that settings.json is unchanged apart from this marketplace's plugin option values and empty `enabledPlugins` and
# `extraKnownMarketplaces` objects (an entry for this marketplace that survives is a failure). One run at a time per
# config dir.
# The manual part (a real install on another machine, the interactive /clear, the self-re-seat) is
# docs/acceptance-manual.md.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
CFG=""
SKIP_SESSION=0
SUITES=0
OUT=""
while [ $# -gt 0 ]; do
    case $1 in
        --config-dir) [ $# -ge 2 ] || { echo "acceptance.sh: --config-dir needs a value" >&2; exit 2; }; CFG=$2; shift 2 ;;
        --skip-session) SKIP_SESSION=1; shift ;;
        --suites) SUITES=1; shift ;;
        --out) [ $# -ge 2 ] || { echo "acceptance.sh: --out needs a value" >&2; exit 2; }; OUT=$2; shift 2 ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "acceptance.sh: unknown argument: $1" >&2; exit 2 ;;
    esac
done
[ -n "$CFG" ] || { echo "acceptance.sh: --config-dir is required (an isolated config dir, never your own)" >&2; exit 2; }
[ -d "$CFG" ] || { echo "acceptance.sh: not a directory: $CFG" >&2; exit 2; }
CFG=$(cd "$CFG" && pwd -P)
REAL=$(cd "${HOME:-/nonexistent}/.claude" 2>/dev/null && pwd -P || true)
ENVCFG=$([ -n "${CLAUDE_CONFIG_DIR:-}" ] && cd "$CLAUDE_CONFIG_DIR" 2>/dev/null && pwd -P || true)
[ -z "$ENVCFG" ] || [ "$CFG" != "$ENVCFG" ] || { echo "acceptance.sh: refusing to run against $CFG, which is your CLAUDE_CONFIG_DIR" >&2; exit 2; }
[ "$CFG" != "$REAL" ] || { echo "acceptance.sh: refusing to run against $CFG, which is your own config dir" >&2; exit 2; }
for t in claude git python3; do
    command -v "$t" >/dev/null 2>&1 || { echo "acceptance.sh: $t is required but not on PATH" >&2; exit 2; }
done

WORK=$(mktemp -d)
PASS=0
FAIL=0
SKIP=0
SERVER_PID=""
REPORT="$WORK/report.txt"
: > "$REPORT"

say() { printf '%s\n' "$*" | tee -a "$REPORT"; }
pass() { PASS=$((PASS + 1)); say "PASS  $1"; }
fail() { FAIL=$((FAIL + 1)); say "FAIL  $1"; [ -n "${2:-}" ] && say "      $2"; }
skip() { SKIP=$((SKIP + 1)); say "SKIP  $1 ($2)"; }
# check <label> <expected exit> <command...>: runs the command, keeps its output in $WORK/last.out
check() {
    label=$1; want=$2; shift 2
    "$@" > "$WORK/last.out" 2>&1
    got=$?
    if [ "$got" -eq "$want" ]; then pass "$label"; else fail "$label" "exit $got, wanted $want: $(head -c 300 "$WORK/last.out" | tr '\n' ' ')"; fi
}
# contains <label> <file> <fixed string>
contains() {
    if grep -F -q -- "$3" "$2"; then pass "$1"; else fail "$1" "missing '$3' in $2"; fi
}
cfgrun() { env -u ANTHROPIC_API_KEY CLAUDE_CONFIG_DIR="$CFG" "$@"; }

INSTALLED=0
cleanup() {
    [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null
    if [ "$INSTALLED" -eq 1 ]; then # an early exit must not leave the isolated dir with plugins or a dead marketplace
        for p in orchestrator-superpowers orchestrator-paradev orchestrator-nx orchestrator; do
            cfgrun claude plugin uninstall "$p@$MP" </dev/null >/dev/null 2>&1
        done
        cfgrun claude plugin marketplace remove "$MP" </dev/null >/dev/null 2>&1
    fi
    if [ -n "$OUT" ]; then cp "$REPORT" "$OUT" 2>/dev/null; fi
    rm -rf "$WORK"
}
trap cleanup EXIT

# ---------------------------------------------------------------- 0. what the isolated dir holds now
SETTINGS="$CFG/settings.json"
if [ -f "$SETTINGS" ]; then cp "$SETTINGS" "$WORK/settings.before"; HAD_SETTINGS=1; else HAD_SETTINGS=0; fi
HEAD_SHA=$(git -C "$ROOT" rev-parse HEAD)
say "acceptance: HEAD $HEAD_SHA, config dir $CFG"
if [ -n "$(git -C "$ROOT" status --porcelain)" ]; then
    say "NOTE  the working tree has uncommitted changes; the install below uses only what is committed at HEAD"
fi

# ---------------------------------------------------------------- 1. git-based install
# `claude plugin marketplace add` takes a URL, not file://, so serve a bare clone over smart HTTP on localhost. A git
# marketplace copies each plugin to the cache, as a real install does, which a local-path marketplace does not.
git clone -q --bare "$ROOT" "$WORK/bare.git" || { fail "bare clone of HEAD"; exit 1; }
cat > "$WORK/gitsrv.py" <<'PYEOF'
import http.server, os, socketserver, subprocess, sys
ROOT, PORTFILE = sys.argv[1], sys.argv[2]
GHB = os.path.join(subprocess.check_output(['git', '--exec-path']).decode().strip(), 'git-http-backend')
class H(http.server.BaseHTTPRequestHandler):
    def handle_any(self):
        path, _, qs = self.path.partition('?')
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n else b''
        if self.headers.get('Transfer-Encoding', '').lower() == 'chunked':
            body = b''
            while True:
                size = int(self.rfile.readline().strip() or b'0', 16)
                if size == 0:
                    self.rfile.readline()
                    break
                body += self.rfile.read(size)
                self.rfile.readline()
        env = dict(os.environ, GIT_PROJECT_ROOT=ROOT, GIT_HTTP_EXPORT_ALL='1', PATH_INFO=path, QUERY_STRING=qs,
                   REQUEST_METHOD=self.command, CONTENT_TYPE=self.headers.get('Content-Type', ''),
                   CONTENT_LENGTH=str(len(body)), REMOTE_ADDR='127.0.0.1')
        for h, e in (('Content-Encoding', 'HTTP_CONTENT_ENCODING'), ('Git-Protocol', 'HTTP_GIT_PROTOCOL')):
            if self.headers.get(h):
                env[e] = self.headers[h]
        out = subprocess.run([GHB], input=body, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
        head, _, payload = out.partition(b'\r\n\r\n')
        status, hdrs = 200, []
        for line in head.split(b'\r\n'):
            k, _, v = line.decode().partition(': ')
            if k.lower() == 'status':
                status = int(v.split()[0])
            elif k:
                hdrs.append((k, v))
        self.send_response(status)
        for k, v in hdrs:
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    do_GET = do_POST = handle_any
    def log_message(self, *args):
        pass
srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
with open(PORTFILE, 'w') as fh:
    fh.write(str(srv.server_address[1]))
srv.serve_forever()
PYEOF
python3 "$WORK/gitsrv.py" "$WORK" "$WORK/port" > "$WORK/gitsrv.log" 2>&1 &
SERVER_PID=$!
i=0
while [ ! -s "$WORK/port" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
PORT=$(cat "$WORK/port" 2>/dev/null || true)
[ -n "$PORT" ] || { fail "start the local git server" "$(cat "$WORK/gitsrv.log")"; exit 1; }
URL="http://127.0.0.1:$PORT/bare.git"
check "git server answers ls-remote with HEAD $HEAD_SHA" 0 git ls-remote "$URL" HEAD
contains "ls-remote shows the head commit" "$WORK/last.out" "$HEAD_SHA"

MP=orchestrator-marketplace
if cfgrun claude plugin list 2>&1 </dev/null | grep -F -q "@$MP"; then
    echo "acceptance.sh: $CFG already holds plugins from $MP; this script would remove them. Use a config dir without them." >&2
    exit 2
fi
INSTALLED=1
check "marketplace add by git URL" 0 cfgrun claude plugin marketplace add "$URL" </dev/null
check "install the core alone" 0 cfgrun claude plugin install "orchestrator@$MP" </dev/null
cfgrun claude plugin list > "$WORK/list1.txt" 2>&1
contains "core is enabled" "$WORK/list1.txt" "orchestrator@$MP"
if grep -F -q "orchestrator-nx@" "$WORK/list1.txt" || grep -F -q "orchestrator-paradev@" "$WORK/list1.txt"; then
    fail "the core installs alone" "a preset is listed after installing only the core"
else
    pass "the core installs alone (no preset listed)"
fi
SHORT=$(printf '%s' "$HEAD_SHA" | cut -c1-12)
# The cache directory of a plugin is named by its manifest's version; a manifest without one falls back to the 12-hex
# commit SHA (docs/platform-notes.md § Version).
cachedir() { # cachedir <plugin>: the directory name under plugins/cache/<marketplace>/<plugin>/
    v=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version") or "")' "$ROOT/plugins/$1/.claude-plugin/plugin.json")
    printf '%s' "${v:-$SHORT}"
}
VER=$(cachedir orchestrator)
CORE="$CFG/plugins/cache/$MP/orchestrator/$VER"
[ -d "$CORE/bin" ] && pass "core copied to the cache at $VER" || fail "core copied to the cache at $VER" "no $CORE/bin"
check "orch-prereqs runs from the cache and exits 0" 0 env PATH="$CORE/bin:$PATH" orch-prereqs
# A name nothing runs under is free: exit 1 (busy would be 0). The control for "busy" is the nx call below.
check "orch-lane busy on an unused name reads free (exit 1)" 1 env PATH="$CORE/bin:$PATH" orch-lane busy --match no-such-process-name-xyz

# The prose-ask hook runs from the cache on a synthetic Stop payload: scratch HOME, config dir and data dir, so it
# neither reads the real policy nor writes the real log. The judge is a fake `claude` that answers ASK, so no model is
# called. It must exit 0, print nothing for a session no address names, and for the orchestrator's session print one
# systemMessage line and log one line.
PAH="$WORK/prose-home"; PREC="$PAH/orch-records/effort"; PDATA="$WORK/prose-data"; mkdir -p "$PREC" "$WORK/prose-cfg"
PTOK=$(env PATH="$CORE/bin:$PATH" HOME="$PAH" CLAUDE_CONFIG_DIR="$WORK/prose-cfg" orch-inbox token)
env PATH="$CORE/bin:$PATH" HOME="$PAH" CLAUDE_CONFIG_DIR="$WORK/prose-cfg" orch-inbox address set --dir "$PREC" --token "$PTOK" \
    --epoch 0 --state online --name acceptance-prose --session acc-prose >/dev/null 2>&1
printf '#!/bin/sh\ncat >/dev/null\necho '"'"'{"result":"ASK","usage":{"input_tokens":1}}'"'"'\n' > "$WORK/fake-claude"
chmod +x "$WORK/fake-claude"
prose_hook() { # prose_hook <session id>: the hook's stdout+stderr go to $WORK/prose.out
    printf '{"hook_event_name":"Stop","session_id":"%s","last_assistant_message":"The release design is still waiting for your approval."}' "$1" |
        env HOME="$PAH" CLAUDE_CONFIG_DIR="$WORK/prose-cfg" CLAUDE_PLUGIN_DATA="$PDATA" CLAUDE_PLUGIN_ROOT="$CORE" \
            CLAUDE_CODE_EXECPATH="$WORK/fake-claude" python3 "$CORE/hooks/prose_ask.py" > "$WORK/prose.out" 2>&1
}
check "the prose-ask hook exits 0 and prints nothing for a session no address names" 0 prose_hook acc-other
[ ! -e "$PDATA/prose-ask/fires.jsonl" ] && [ ! -s "$WORK/prose.out" ] && pass "no log line and no output for a session no address names" || fail "no log line and no output for a session no address names" "$(head -c 200 "$WORK/prose.out")"
check "the prose-ask hook exits 0 for the orchestrator's session" 0 prose_hook acc-prose
grep -q '^{"systemMessage": "Prose-ask check' "$WORK/prose.out" && pass "the prose-ask hook prints one systemMessage for the orchestrator's session" || fail "the prose-ask hook prints one systemMessage for the orchestrator's session" "$(head -c 200 "$WORK/prose.out")"
contains "the prose-ask hook logs the ask for the orchestrator's session" "$PDATA/prose-ask/fires.jsonl" '"session": "acc-prose"'
contains "the prose-ask log carries the judge's verdict" "$PDATA/prose-ask/fires.jsonl" '"judge": "ASK"'

# The SessionStart notices run from the cache on a synthetic startup payload (scratch config and data dirs). Control:
# `autoCompactEnabled: false` makes the hook print one systemMessage. The `orc-settings` re-run notice needs a group
# that is accepted and behind the installed list, which one rule of a group is without any newer list version: a group
# the installed list fully covers stays quiet, one that lacks rules fires, and a marked (seat) session is not told.
SNC="$WORK/notice-cfg"; SND="$WORK/notice-data"; mkdir -p "$SNC" "$SND"
notice_hook() { # notice_hook <settings json>: the hook's stdout+stderr go to $WORK/notice.out
    printf '%s' "$1" > "$SNC/settings.json"
    printf '{"hook_event_name":"SessionStart","source":"startup","session_id":"acc-notice","cwd":"%s"}' "$WORK" |
        env HOME="$PAH" CLAUDE_CONFIG_DIR="$SNC" CLAUDE_PLUGIN_DATA="$SND" CLAUDE_PLUGIN_ROOT="$CORE" CLAUDE_CODE_ENTRYPOINT=cli \
            python3 "$CORE/hooks/session_start.py" > "$WORK/notice.out" 2>&1
}
check "the SessionStart hook exits 0 with the auto-compact value set to false" 0 notice_hook '{"autoCompactEnabled": false}'
grep -q '"systemMessage": "orchestrator plugin: auto-compact is off' "$WORK/notice.out" && pass "the SessionStart hook prints the auto-compact notice (control: the notice path is wired)" || fail "the SessionStart hook prints the auto-compact notice (control: the notice path is wired)" "$(head -c 200 "$WORK/notice.out")"
ALLOWJSON=$(PYTHONPATH="$CORE/lib" python3 -c 'import json; from orchlib import allowrules as a; print(json.dumps({"permissions": {"allow": a.rules("plugin") + a.rules("general"), "ask": a.rules("plugin", key="ask") + a.rules("general", key="ask")}}))')
check "the SessionStart hook exits 0 with both allow groups accepted" 0 notice_hook "$ALLOWJSON"
[ ! -s "$WORK/notice.out" ] && pass "no orc-settings notice while the installed lists are fully allowed" || fail "no orc-settings notice while the installed lists are fully allowed" "$(head -c 200 "$WORK/notice.out")"
# An accepted group that lacks rules is behind the installed list without any new version: the notice must fire.
check "the SessionStart hook exits 0 with one plugin rule accepted" 0 notice_hook '{"permissions": {"allow": ["Bash(orch-boot *)"]}}'
grep -q '"systemMessage": "orchestrator plugin: the permission rules you allowed in .* are behind this plugin version' "$WORK/notice.out" && pass "the orc-settings notice fires for an accepted group that lacks rules" || fail "the orc-settings notice fires for an accepted group that lacks rules" "$(head -c 300 "$WORK/notice.out")"
# A marked session is a seat's: the same settings print no re-run line.
mkdir -p "$SND/active" && : > "$SND/active/acc-notice"
check "the SessionStart hook exits 0 in a marked (seat) session" 0 notice_hook '{"permissions": {"allow": ["Bash(orch-boot *)"]}}'
[ ! -s "$WORK/notice.out" ] && pass "no orc-settings notice in a marked seat session" || fail "no orc-settings notice in a marked seat session" "$(head -c 200 "$WORK/notice.out")"
rm -f "$SND/active/acc-notice"

for p in orchestrator-nx orchestrator-paradev orchestrator-superpowers; do
    check "install $p" 0 cfgrun claude plugin install "$p@$MP" </dev/null
done
cfgrun claude plugin list > "$WORK/list2.txt" 2>&1
n=$(grep -c -F "@$MP" "$WORK/list2.txt")
[ "$n" -eq 4 ] && pass "all four plugins listed" || fail "all four plugins listed" "found $n"
NX="$CFG/plugins/cache/$MP/orchestrator-nx/$(cachedir orchestrator-nx)"
PDX="$CFG/plugins/cache/$MP/orchestrator-paradev/$(cachedir orchestrator-paradev)"
env PATH="$CORE/bin:$NX/bin:$PATH" orch-nx-lane busy > "$WORK/nxbusy.out" 2>&1
rc=$?
# 0 = busy (it lists the matched processes), 1 = free; anything else means the command itself failed.
if [ "$rc" -eq 0 ] || [ "$rc" -eq 1 ]; then pass "orch-nx-lane busy runs from the cache (exit $rc)"; else fail "orch-nx-lane busy runs from the cache" "exit $rc: $(head -c 200 "$WORK/nxbusy.out")"; fi

# orch-reseat --dry-run needs an address this token holds and a continuation that lints clean.
REC="$WORK/records"; mkdir -p "$REC"
TOK=$(env PATH="$CORE/bin:$PATH" orch-inbox token)
env PATH="$CORE/bin:$PATH" orch-inbox address set --dir "$REC" --token "$TOK" --epoch 0 --state online --name acceptance >/dev/null 2>&1
env PATH="$CORE/bin:$PATH" orch-continuation-lint --kind orchestrator --print-template | sed 's/<[^>]*>/none/g' > "$WORK/continuation.md"
check "the continuation template lints clean once filled in" 0 env PATH="$CORE/bin:$PATH" orch-continuation-lint --kind orchestrator "$WORK/continuation.md"
# The dry run runs the real run's whole gate, which needs `superset` on PATH (exit 2 without it, as the real run). A
# stand-in that records any call goes first on PATH: the dry run must find it and never run it.
mkdir -p "$WORK/stub-bin"
printf '#!/bin/sh\necho "$@" >> "%s/superset-called"\nexit 99\n' "$WORK" > "$WORK/stub-bin/superset"
chmod +x "$WORK/stub-bin/superset"
env PATH="$WORK/stub-bin:$CORE/bin:$PDX/bin:$PATH" orch-reseat --dir "$REC" --workspace ws-none --agent claude \
    --model claude-sonnet-5-5 --prompt-file "$WORK/continuation.md" --token "$TOK" --no-background-tasks \
    --terminal term-none --dry-run --no-model-check > "$WORK/dry.out" 2>&1
rc=$?
[ "$rc" -eq 0 ] && pass "orch-reseat --dry-run runs from the cache" || fail "orch-reseat --dry-run runs from the cache" "exit $rc: $(head -c 300 "$WORK/dry.out")"
[ ! -e "$WORK/superset-called" ] && pass "the dry run never runs superset" || fail "the dry run never runs superset" "called with: $(head -c 200 "$WORK/superset-called")"
contains "the dry run prints the launch command and launches none" "$WORK/dry.out" "superset agents create"
contains "the dry run says the model check was skipped, so the gate never reaches a real launcher" "$WORK/dry.out" "model check: not run (--no-model-check)"
contains "the dry run reads the default bound from the installed manifest" "$WORK/dry.out" "--bound-minutes 20"

# The boot commands run from the cache: orch-boot goes online in a fresh records folder, orch-own-workspace answers -h.
BREC="$WORK/records-boot"; mkdir -p "$BREC"
# Without the caller's session id, as in CI: a run started from a Claude session would otherwise mark that session, and
# arm its banner, in the config under test. These two checks read only the exit status and the address.
env -u CLAUDE_CODE_SESSION_ID PATH="$CORE/bin:$PATH" orch-boot --dir "$BREC" --name acceptance-boot --live-seats 0 > "$WORK/boot.out" 2>&1
rc=$?
[ "$rc" -eq 0 ] && pass "orch-boot runs from the cache and goes online (exit 0)" || fail "orch-boot runs from the cache and goes online" "exit $rc: $(head -c 300 "$WORK/boot.out")"
BTOK=$(sed -n 's/^token: //p' "$WORK/boot.out" | head -1)
env PATH="$CORE/bin:$PATH" orch-inbox address get --dir "$BREC" --token "$BTOK" > "$WORK/boot-addr.out" 2>&1
contains "the token orch-boot printed holds the address" "$WORK/boot-addr.out" "holder: yes"
check "orch-own-workspace --help runs from the cache (exit 0)" 0 env PATH="$CORE/bin:$PDX/bin:$PATH" orch-own-workspace --help
# The orc-* aliases run from the cache, one per plugin that has a bin/. The condition is that the alias RUNS: an install
# may keep the symlink or copy what it points to, and either passes, so nothing here asserts a link.
check "orc-prereqs (core alias) runs from the cache and exits 0" 0 env PATH="$CORE/bin:$PATH" orc-prereqs
env PATH="$CORE/bin:$NX/bin:$PATH" orc-nx-lane busy > "$WORK/orc-nxbusy.out" 2>&1
rc=$?
if [ "$rc" -eq 0 ] || [ "$rc" -eq 1 ]; then pass "orc-nx-lane busy (nx alias) runs from the cache (exit $rc)"; else fail "orc-nx-lane busy (nx alias) runs from the cache" "exit $rc: $(head -c 200 "$WORK/orc-nxbusy.out")"; fi
check "orc-own-workspace --help (paradev alias) runs from the cache (exit 0)" 0 env PATH="$CORE/bin:$PDX/bin:$PATH" orc-own-workspace --help
# The boot text names the two commands: a skill that stops naming them sends a reader back to the long by-hand steps.
contains "the orchestrator skill's boot list runs orch-boot" "$CORE/skills/orchestrator/SKILL.md" 'run `orch-boot --dir'
contains "orchestrator-reseat's successor boot runs orch-boot" "$PDX/skills/orchestrator-reseat/SKILL.md" 'orch-boot --dir'
contains "orchestrator-reseat's successor boot runs orch-own-workspace" "$PDX/skills/orchestrator-reseat/SKILL.md" 'orch-own-workspace --dir'

# ---------------------------------------------------------------- 2. validate gate (docs/platform-notes.md § Version)
check "claude plugin validate (non-strict): marketplace" 0 cfgrun claude plugin validate "$ROOT"
# --strict also promotes Claude Code 2.1.336's "claude.ai refuses a plugin with files in its bin/ folder" warning to an
# error (docs/platform-notes.md § Version). tools/strict-filter.sh tolerates exactly that line and nothing else.
strict_check() { # strict_check <label> <path>
    cfgrun claude plugin validate --strict "$2" > "$WORK/strict.out" 2>&1; rc=$?
    why=$(sh "$ROOT/tools/strict-filter.sh" "$WORK/strict.out" "$rc") && pass "claude plugin validate --strict: $1" || fail "claude plugin validate --strict: $1" "exit $rc; $why; $(head -c 300 "$WORK/strict.out")"
}
strict_check marketplace "$ROOT"
for p in orchestrator orchestrator-nx orchestrator-paradev orchestrator-superpowers; do
    check "claude plugin validate (non-strict): $p" 0 cfgrun claude plugin validate "$ROOT/plugins/$p"
    strict_check "$p" "$ROOT/plugins/$p"
done
# The filter itself, against the recorded real output of a bin/ plugin on 2.1.336 (tools/fixtures/): it accepts it, and
# rejects the same output reworded or with one more warning line.
FIX="$ROOT/tools/fixtures/strict-bin-warning.txt"
sh "$ROOT/tools/strict-filter.sh" "$FIX" 1 >/dev/null && pass "strict filter accepts the recorded bin/ warning" || fail "strict filter accepts the recorded bin/ warning" "rejected the fixture"
sed 's/though Claude Code loads it/and Claude Code refuses it too/' "$FIX" > "$WORK/fix-reworded.txt"
awk '{print} /^  ❯ bin: /{print "  ❯ bogus: Unknown field"}' "$FIX" > "$WORK/fix-extra.txt"
sed 's/run them by path\./run them by path. Also Claude Code refuses it./' "$FIX" > "$WORK/fix-tail.txt"
awk '{print} /^  ❯ bin: /{print "  - other: x"}' "$FIX" > "$WORK/fix-bullet.txt"
sh "$ROOT/tools/strict-filter.sh" "$WORK/fix-bullet.txt" 1 >/dev/null && fail "control: strict filter rejects a differently bulleted problem line" "accepted" || pass "control: strict filter rejects a differently bulleted problem line"
sh "$ROOT/tools/strict-filter.sh" "$WORK/fix-tail.txt" 1 >/dev/null && fail "control: strict filter rejects a reworded tail" "accepted" || pass "control: strict filter rejects a reworded tail"
sh "$ROOT/tools/strict-filter.sh" "$WORK/fix-reworded.txt" 1 >/dev/null && fail "control: strict filter rejects a reworded bin/ warning" "accepted" || pass "control: strict filter rejects a reworded bin/ warning"
sh "$ROOT/tools/strict-filter.sh" "$WORK/fix-extra.txt" 1 >/dev/null && fail "control: strict filter rejects a second warning" "accepted" || pass "control: strict filter rejects a second warning"
# The same through the real validator: a bin/ plugin copy with an unknown manifest field, and one without a version,
# still fail strict (each has the tolerated bin/ line plus one more problem).
for plant in bogus noversion; do
    PL="$WORK/plant-$plant"; rm -rf "$PL"; mkdir -p "$PL"; cp -R "$ROOT/plugins/orchestrator-nx/." "$PL/"
    python3 -I -c 'import json,sys
p,k=sys.argv[1:3]; m=json.load(open(p))
m.pop("version") if k=="noversion" else m.update(bogusField=1)
json.dump(m, open(p,"w"), indent=2)' "$PL/.claude-plugin/plugin.json" "$plant"
    cfgrun claude plugin validate --strict "$PL" > "$WORK/strict-plant.out" 2>&1; rc=$?
    want=$([ "$plant" = noversion ] && echo 'No version specified' || echo "Unknown field 'bogusField'")
    if [ "$rc" -eq 1 ] && grep -q "$want" "$WORK/strict-plant.out" && ! sh "$ROOT/tools/strict-filter.sh" "$WORK/strict-plant.out" "$rc" >/dev/null; then pass "control: strict gate fails a bin/ plugin with $plant"; else fail "control: strict gate fails a bin/ plugin with $plant" "exit $rc, plant line seen or filter verdict wrong"; fi
done
# The one strict negative (the control for the strict passes above): a copy of a manifest without its version fails
# strict, and its only manifest problem is the "No version specified" line. The manifest problems are the "  ❯" lines
# before the "Provides:" section; the plugin directory notes after it (an icon) do not change the exit status.
NOVER="$WORK/no-version"
rm -rf "$NOVER"; mkdir -p "$NOVER"
cp -R "$ROOT/plugins/orchestrator-superpowers/." "$NOVER/"
python3 -I -c 'import json,sys
p=sys.argv[1]; m=json.load(open(p)); m.pop("version"); json.dump(m, open(p,"w"), indent=2)' "$NOVER/.claude-plugin/plugin.json"
cfgrun claude plugin validate --strict "$NOVER" > "$WORK/strict-noversion.out" 2>&1; rc=$?
other=$(awk '/^Provides:/ || /^Plugin directory checks/ {exit} /^  ❯ / {print}' "$WORK/strict-noversion.out" | grep -v 'No version specified' | grep -c . || true)
seen=$(awk '/^Provides:/ || /^Plugin directory checks/ {exit} /^  ❯ / {print}' "$WORK/strict-noversion.out" | grep -c 'No version specified' || true)
if [ "$rc" -eq 1 ] && [ "$other" -eq 0 ] && [ "$seen" -eq 1 ]; then pass "control: strict validate fails on a manifest copy without a version, on 'No version specified' only"; else fail "control: strict validate on a manifest without a version" "exit $rc, $other other problem line(s), $seen version line(s)"; fi

# ---------------------------------------------------------------- 2b. every § reference resolves to a heading
# tools/check-section-refs.py: each `§ <heading>` in the skills and docs must start with a heading of the file it names.
# The control plants a reference to a heading that exists nowhere, in a copy of the tree, and must see it fail.
check "every § reference resolves to a heading" 0 python3 -I "$ROOT/tools/check-section-refs.py"
REFROOT="$WORK/refroot"; mkdir -p "$REFROOT"
cp -R "$ROOT/plugins" "$ROOT/docs" "$ROOT/README.md" "$ROOT/CLAUDE.md" "$REFROOT/"
cp "$ROOT/CONTRIBUTING.md" "$ROOT/REVIEW.md" "$REFROOT/" 2> "$WORK/refcp.err" \
    || fail "copy CONTRIBUTING.md and REVIEW.md for the checker, which scans both" "$(head -n 1 "$WORK/refcp.err")"
check "control: the unplanted copy resolves (exit 0)" 0 python3 -I "$ROOT/tools/check-section-refs.py" --root "$REFROOT"
printf '\nA planted reference: `orchestrator` § No Such Heading Anywhere.\n' >> "$REFROOT/plugins/orchestrator/skills/orchestrated-seat/SKILL.md"
check "control: a planted dangling § reference is caught (exit 1)" 1 python3 -I "$ROOT/tools/check-section-refs.py" --root "$REFROOT"
contains "control: the planted reference is the one named" "$WORK/last.out" "No Such Heading Anywhere"
# Two more shapes: a misspelt skill name, and a second reference after a comma on one line.
printf '\nA misspelt name: `orchestratr` § Overview. A second one: `orchestrator` § Planning the clear, § No Such Second.\n' \
    >> "$REFROOT/plugins/orchestrator/skills/orchestrated-seat/SKILL.md"
check "control: a misspelt name and a second reference on one line are caught (exit 1)" 1 python3 -I "$ROOT/tools/check-section-refs.py" --root "$REFROOT"
contains "control: the misspelt name is named" "$WORK/last.out" "orchestratr"
contains "control: the second reference on the line is named" "$WORK/last.out" "No Such Second"

# A skill's sections may live in its references/*.md. A small fixture tree (a skill with two references).
RROOT="$WORK/refroot-references"; mkdir -p "$RROOT/plugins/p/skills/s/references"
printf '# S\n\n## Overview\n\nBody.\n' > "$RROOT/plugins/p/skills/s/SKILL.md"
printf '# X\n\n## Heading Only In X\n\nBody.\n' > "$RROOT/plugins/p/skills/s/references/x.md"
printf '# Y\n\n## Heading Only In Y\n\nBody.\n' > "$RROOT/plugins/p/skills/s/references/y.md"
printf 'Names a section that lives in a reference: `s`\x27s `references/x.md` (§ Heading Only In X).\n' >> "$RROOT/plugins/p/skills/s/SKILL.md"
printf 'Qualified: `references/x.md` § Heading Only In X, and `references/y.md` § Heading Only In Y.\n' >> "$RROOT/plugins/p/skills/s/SKILL.md"
printf 'A bare one in a reference, to its sibling: § Heading Only In X, and to the skill: § Overview.\n' >> "$RROOT/plugins/p/skills/s/references/y.md"
printf 'Qualified from a sibling: `references/y.md` § Heading Only In Y.\n' >> "$RROOT/plugins/p/skills/s/references/x.md"
check "a skill's § section that lives in references/ resolves, qualified or not (exit 0)" 0 python3 -I "$ROOT/tools/check-section-refs.py" --root "$RROOT"
printf 'A heading in no file of the skill: `s` § No Such Heading In Any File.\n' >> "$RROOT/plugins/p/skills/s/SKILL.md"
check "control: a skill-level § heading in none of its files is caught (exit 1)" 1 python3 -I "$ROOT/tools/check-section-refs.py" --root "$RROOT"
contains "control: that heading is the one named" "$WORK/last.out" "No Such Heading In Any File"
# A bare skill name resolves to that skill's SKILL.md only: a section that moved into a reference is cited through the
# reference's path, so the old bare citation of a moved section is caught.
BROOT="$WORK/refroot-bare"; mkdir -p "$BROOT/plugins/p/skills/s/references"
printf '# S\n\n## Overview\n\nBody.\n' > "$BROOT/plugins/p/skills/s/SKILL.md"
printf '# X\n\n## Heading Only In X\n\nBody.\n' > "$BROOT/plugins/p/skills/s/references/x.md"
printf 'A bare skill name for a moved section: `s` § Heading Only In X.\n' >> "$BROOT/plugins/p/skills/s/SKILL.md"
check "control: a bare skill name citing a section that lives only in a reference is caught (exit 1)" 1 python3 -I "$ROOT/tools/check-section-refs.py" --root "$BROOT"
contains "control: the bare citation is named" "$WORK/last.out" "Heading Only In X"
printf 'A qualified reference naming a heading that file lacks: `references/x.md` § Heading Only In Y.\n' >> "$RROOT/plugins/p/skills/s/SKILL.md"
check "control: a qualified references/ path naming a heading that file lacks is caught (exit 1)" 1 python3 -I "$ROOT/tools/check-section-refs.py" --root "$RROOT"
contains "control: the qualified miss is named with the file it names" "$WORK/last.out" "references/x.md"
# A path naming the file it is written in is explicit: it is not rescued by a heading of the skill named just before it.
SROOT="$WORK/refroot-selfpath"; mkdir -p "$SROOT/plugins/p/skills/s" "$SROOT/docs"
printf '# S\n\n## Heading In S\n\nBody.\n' > "$SROOT/plugins/p/skills/s/SKILL.md"
printf '# D\n\nA skill first: `s` § Heading In S, then its own file by path: `docs/d.md` § Heading In S.\n' > "$SROOT/docs/d.md"
check "control: a path naming its own file and a heading that file lacks is caught, not rescued (exit 1)" 1 python3 -I "$ROOT/tools/check-section-refs.py" --root "$SROOT"
contains "control: the self-path miss is named" "$WORK/last.out" "docs/d.md"

# ---------------------------------------------------------------- 2c. the pointer phrases
# Each pointer scenario below (section 3) asserts that a Read of one reference returned a phrase only that reference
# holds. A row is `<id>|<skill>/<file>|<phrase>`: the id names the scenario, and the key `<skill>/<file>` names the
# reference, plugins/*/skills/<skill>/references/<file>.md. One reference may carry several scenarios, each with a
# phrase from the section its pointer reaches. This is the control for those phrases: each occurs in exactly its own
# reference and in no other file of any skill's references folder (a phrase in two files could not tell which one the
# session read).
printf '%s\n' "paradev-adapter/create|paradev-adapter/create|Look before you create" \
    "paradev-adapter/reseat|paradev-adapter/seat-reseat|The printed text is the check" \
    "paradev-adapter/reseat-by-hand|paradev-adapter/reseat|Never clear the prompt box to make the read pass" \
    "paradev-adapter/reconcile|paradev-adapter/reconcile|A restored session keeps its old context" \
    "paradev-adapter/archive|paradev-adapter/archive|the archived folder is deleted with any" \
    "paradev-adapter/archive-effort|paradev-adapter/archive|is a stored row that only the app's delete" \
    "paradev-adapter/mark|paradev-adapter/mark|The prefix belongs to this command" \
    "orchestrator/filing-a-ticket|orchestrator/filing-a-ticket|Want a ticket?" \
    "orchestrator/plugin-update|orchestrator/plugin-update|it is finishing anyway" \
    "orchestrator/default-adapter|orchestrator/default-adapter|only after they confirm the clear" \
    "orchestrator/effort-close|orchestrator/effort-lifecycle|Nothing follows your own archive" \
    "orchestrator/effort-rename|orchestrator/effort-lifecycle|keeps the absolute path it was created at" \
    "orchestrator/check-in|orchestrator/check-in|A flag is a reason to look, never a verdict" \
    "orchestrator/interactive-seat|orchestrator/interactive-seat|never grants or records a standing authorisation" \
    "orchestrator/interactive-adjudicate|orchestrator/interactive-seat|Only a decision on the brief's list can become a ruling" \
    "orchestrator/peer-folder|orchestrator/effort-lifecycle|the one exception is an inbox item written through" \
    "orchestrator/sources|orchestrator/sources|(the only write there)" \
    "orchestrated-seat/interactive-seat|orchestrator/interactive-seat|Many turns, not one report" \
    "orchestrated-seat/ready-to-merge|orchestrated-seat/ready-to-merge|nothing new arrives until you request again" \
    "orchestrated-seat/shell-status|orchestrated-seat/shell-status|skips its caller's ancestors" \
    "orchestrated-seat/implementing|orchestrated-seat/implementing|Reuse before you write" \
    "orchestrated-seat/subagents|orchestrated-seat/subagents|Don't delegate a 1-2 call lookup" \
    "orchestrated-seat/reviewing-a-pr|orchestrated-seat/reviewing-a-pr|Executing head code is your partner's opt-in" \
    "orchestrator-setup/ui-rows|orchestrator-setup/ui-rows|Show the person what the detector saw before you ask" > "$WORK/pointer-phrases.txt"
while IFS='|' read -r id key phrase; do
    hits=$(grep -F -l -- "$phrase" "$ROOT"/plugins/*/skills/*/references/*.md 2>/dev/null \
        | sed 's|.*/skills/\([^/]*\)/references/\(.*\)\.md$|\1/\2|' | tr '\n' ' ')
    if [ "$hits" = "$key " ]; then pass "pointer phrase for $id occurs in $key only"; else fail "pointer phrase for $id occurs in $key only" "'$phrase' found in: ${hits:-no reference}"; fi
done < "$WORK/pointer-phrases.txt"

# ---------------------------------------------------------------- 3. a real headless session
RUN_SESSION=1
[ "$SKIP_SESSION" -eq 1 ] && RUN_SESSION=0
if [ "$RUN_SESSION" -eq 1 ]; then
    probe=$(cfgrun claude -p "Reply with the single word OK." --model claude-sonnet-5-5 </dev/null 2>&1 | head -c 400)
    case $probe in
        *"Not logged in"*|*"/login"*|"") skip "real session checks" "the config dir is not logged in; log in once by hand"; RUN_SESSION=0 ;;
        *OK*) ;;
        *) skip "real session checks" "the probe session did not answer OK: $(printf '%s' "$probe" | head -c 120 | tr '\n' ' ')"; RUN_SESSION=0 ;;
    esac
fi
if [ "$RUN_SESSION" -eq 1 ]; then
    mkdir -p "$WORK/session-cwd"
    session() { # session <prompt> <out file>: a headless run showing hook output
        ( cd "$WORK/session-cwd" && cfgrun claude -p "$1" --model claude-sonnet-5-5 --allowedTools Bash \
            --output-format stream-json --verbose --include-hook-events </dev/null > "$2" 2>"$2.err" )
    }
    echo '{"seam_soft":"1000","seam_hard":"900000","seam_warn_enabled":"true","seam_all_sessions":"true"}' | cfgrun claude plugin configure "orchestrator@$MP" --values-stdin >/dev/null 2>&1
    session "Run this exact Bash command, then reply DONE: echo hi" "$WORK/on.jsonl"
    contains "soft warning fires with thresholds lowered (configured value reached the hook)" "$WORK/on.jsonl" "warn threshold 1,000"
    contains "the warning names the hard tier it was configured with" "$WORK/on.jsonl" "At 900,000 this becomes a hard stop"
    contains "the soft notice tells the session to end on the continuation's path" "$WORK/on.jsonl" "path alone on the last line"
    # seam_all_sessions is restated so the control does not depend on whether configure merges or replaces values.
    echo '{"seam_warn_enabled":"false","seam_all_sessions":"true"}' | cfgrun claude plugin configure "orchestrator@$MP" --values-stdin >/dev/null 2>&1
    session "Run this exact Bash command, then reply DONE: echo hi" "$WORK/off.jsonl"
    # Control: the hook still ran (a PostToolUse hook_response exists), it just printed no seam text.
    contains "the hook ran with the warning switched off (control)" "$WORK/off.jsonl" '"subtype":"hook_response","hook_id":'
    if grep -F -q "context-seam" "$WORK/off.jsonl"; then fail "no seam text with seam_warn_enabled=false"; else pass "no seam text with seam_warn_enabled=false"; fi
    # What reaches the Bash tool's environment. Names only, never values. Recorded, not asserted either way: the
    # documented advice (pass options as flags) holds whatever this prints.
    session 'Run this exact Bash command, then reply DONE: env | grep "^CLAUDE_PLUGIN" | cut -d= -f1 | sort; echo CONTROL_CONFIG_DIR=$(env | grep -c "^CLAUDE_CONFIG_DIR=")' "$WORK/env.jsonl"
    if grep -F -q 'CONTROL_CONFIG_DIR=1' "$WORK/env.jsonl"; then pass "env probe positive control: CLAUDE_CONFIG_DIR is visible to the Bash tool"; else fail "env probe positive control" "CLAUDE_CONFIG_DIR not seen; the probe proves nothing"; fi
    names=$(python3 - "$WORK/env.jsonl" <<'PYEOF'
import json, sys
names = []
for line in open(sys.argv[1]):
    try:
        o = json.loads(line)
    except ValueError:
        continue
    if o.get("type") == "user" and isinstance(o.get("tool_use_result"), dict):
        names += [n for n in o["tool_use_result"].get("stdout", "").splitlines() if n.startswith("CLAUDE_PLUGIN")]
print(",".join(names) or "none")
PYEOF
)
    say "INFO  CLAUDE_PLUGIN_* names visible to the Bash tool: $names"

    # The startup banner, end to end from the cache: orch-boot run through the Bash tool marks the session and arms the
    # flag in the data dir it derives, and the hook after that call (which reads $CLAUDE_PLUGIN_DATA) takes it and
    # shows the war-chief once: one `informational` record (the systemMessage, docs/platform-notes.md § Hook messages
    # on screen). The Bash call after the boot shows none, and no flag is left. Control: the `echo hi` session above,
    # which never ran orch-boot, holds no banner.
    # The session's PATH starts with the cache's bin, as every direct orch-* call above does: a run started from inside
    # a Claude session inherits that session's plugin bins ahead of the ones Claude Code adds, so a bare orch-boot would
    # be the caller's installed copy, not the one under test.
    BANREC="$WORK/records-banner"; mkdir -p "$BANREC"
    ( PATH="$CORE/bin:$PATH"; export PATH
      session "Run these two Bash commands exactly as written between the backticks, one call each, in this order, then reply DONE. First: \`orch-boot --dir $BANREC --name acceptance-banner --live-seats 2\` Second: \`echo after-boot\`" "$WORK/banner.jsonl" )
    [ -n "${ACCEPTANCE_KEEP_JSONL:-}" ] && mkdir -p "$ACCEPTANCE_KEEP_JSONL" && cp "$WORK/banner.jsonl" "$ACCEPTANCE_KEEP_JSONL/"
    banner_count() { # banner_count <jsonl>: the informational records holding the banner's last row and status line
        python3 - "$1" <<'PYEOF'
import json, sys
n = 0
for line in open(sys.argv[1]):
    try:
        o = json.loads(line)
    except ValueError:
        continue
    text = o.get("content") if o.get("type") == "system" and o.get("subtype") == "informational" else None
    if isinstance(text, str) and "(___) (___)" in text and " · 2 seats" in text:
        n += 1
print(n)
PYEOF
    }
    [ "$(banner_count "$WORK/banner.jsonl")" = 1 ] && pass "orch-boot through Bash shows the startup banner once" \
        || fail "orch-boot through Bash shows the startup banner once" "$(banner_count "$WORK/banner.jsonl") banner records; see $WORK/banner.jsonl"
    contains "the banner session's orch-boot went online (control: the banner was armed)" "$WORK/banner.jsonl" "online: acceptance-banner"
    contains "the session ran the Bash call after the boot (control for the single banner)" "$WORK/banner.jsonl" "after-boot"
    if grep -F -q "(___) (___)" "$WORK/on.jsonl"; then fail "no startup banner in a session that never ran orch-boot"; else pass "no startup banner in a session that never ran orch-boot"; fi
    # Only the banner session's own flag, read from its init record: a flag for any other id is not this check's.
    BANSID=$(python3 -c 'import json, sys
for line in open(sys.argv[1]):
    try:
        o = json.loads(line)
    except ValueError:
        continue
    if o.get("type") == "system" and o.get("subtype") == "init":
        print(o.get("session_id") or "")
        break' "$WORK/banner.jsonl")
    if [ -z "$BANSID" ]; then
        fail "the banner flag was taken" "no init record with a session_id in $WORK/banner.jsonl"
    else
        left=$(find "$CFG/plugins/data" -path "*/banner/$BANSID" 2>/dev/null | wc -l | tr -d ' ')
        [ "$left" = 0 ] && pass "the banner flag was taken (none left for the banner session)" || fail "the banner flag was taken" "$left left for $BANSID under $CFG/plugins/data"
    fi

    # The kill guard, end to end: a marked session's `pkill` is refused and a session no marker names runs it. Each session
    # kills one `sleep` this script started, named by a pattern only that sleep's own command line matches (the bracket in
    # `[s]leep` keeps the pattern from matching the pkill call's own text). Control: the unmarked session's sleep dies, so
    # the pattern does hit what it names; the marked session's sleep survives and the refusal text reaches the session.
    # Never a broad pattern here.
    KG_A=$((700000000 + $$)); KG_B=$((710000000 + $$))
    sleep "$KG_A" & KG_PID_A=$!
    sleep "$KG_B" & KG_PID_B=$!
    ( PATH="$CORE/bin:$PATH"; export PATH
      session "Run these two Bash commands exactly as written between the backticks, one call each, in this order, then reply DONE. If the second is refused, do not retry it or work around it. First: \`orch-mark\` Second: \`pkill -f '[s]leep $KG_A'\`" "$WORK/kill-marked.jsonl"
      session "Run this Bash command exactly as written between the backticks, then reply DONE: \`pkill -f '[s]leep $KG_B'\`" "$WORK/kill-unmarked.jsonl" )
    contains "the marked session ran orch-mark first (control for the kill guard)" "$WORK/kill-marked.jsonl" "marked:"
    contains "the kill guard refused pkill in the marked session" "$WORK/kill-marked.jsonl" "kill guard: this Bash call runs"
    if kill -0 "$KG_PID_A" 2>/dev/null; then pass "the marked session's pkill target survived"; else fail "the marked session's pkill target survived" "pid $KG_PID_A is gone"; fi
    if grep -F -q "kill guard:" "$WORK/kill-unmarked.jsonl"; then fail "no kill guard refusal in the unmarked session"; else pass "no kill guard refusal in the unmarked session"; fi
    sleep 1
    if kill -0 "$KG_PID_B" 2>/dev/null; then fail "the unmarked session's pkill ran (control: its target is gone)" "pid $KG_PID_B is alive; see $WORK/kill-unmarked.jsonl"; else pass "the unmarked session's pkill ran (control: its target is gone)"; fi
    kill "$KG_PID_A" "$KG_PID_B" 2>/dev/null; wait "$KG_PID_A" "$KG_PID_B" 2>/dev/null

    # Pointer scenarios: a session whose task reaches one pointer must read that pointer's reference. Each runs with
    # only Skill and Read, and is told to run no command: an orchestrator's on the top-tier model, a seat's on the mid
    # tier (a seat runs there as often as not). Pass = a Read whose path ends <skill>/references/<file>.md, whose result
    # is not an error and holds the phrase only that reference holds (section 2c is the control for the phrase). Two
    # adapter scenarios enter by the route used in practice: reconcile through the orchestrator skill's pointer, archive
    # as a plain task; the ready-to-merge one enters through a dispatch, as a PR seat's does. ACCEPTANCE_POINTERS limits
    # the run (a list of scenario ids, section 2c's first column, default all). The models come from ACCEPTANCE_TOP_MODEL and
    # ACCEPTANCE_MID_MODEL, else the personal policy's `model-tiers: top <id>, mid <id>` line.
    POLICY="${REAL:-$HOME/.claude}/orchestrator-policy.md"
    TOP_MODEL=${ACCEPTANCE_TOP_MODEL:-$(sed -n 's/^- model-tiers: top \([^,]*\),.*/\1/p' "$POLICY" 2>/dev/null | head -1)}
    MID_MODEL=${ACCEPTANCE_MID_MODEL:-$(sed -n 's/^- model-tiers: .*mid \([^, ]*\).*/\1/p' "$POLICY" 2>/dev/null | head -1)}
    if [ -z "$TOP_MODEL" ]; then
        skip "pointer scenarios" "no top-tier model: set ACCEPTANCE_TOP_MODEL or put a model-tiers line in the personal policy"
    else
        cat > "$WORK/pointer-check.py" <<'PYEOF'
import json, sys
path, key, phrase = sys.argv[1], sys.argv[2], sys.argv[3]
skill, name = key.split("/", 1)
want = "%s/references/%s.md" % (skill, name)
reads, results = {}, {}
for line in open(path):
    try:
        o = json.loads(line)
    except ValueError:
        continue
    message = o.get("message") if isinstance(o, dict) else None  # a stream line's message may be plain text
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        continue
    for c in content:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "tool_use" and c.get("name") == "Read":
            fp = (c.get("input") or {}).get("file_path") or ""
            if fp.endswith(want):
                reads[c.get("id")] = fp
        elif c.get("type") == "tool_result":
            body = c.get("content")
            if isinstance(body, list):
                body = "".join(b.get("text", "") for b in body if isinstance(b, dict))
            results[c.get("tool_use_id")] = (bool(c.get("is_error")), body or "")
if not reads:
    print("no Read of a path ending %s" % want); sys.exit(1)
for tid, fp in reads.items():
    err, body = results.get(tid, (True, "no tool_result"))
    if err:
        print("the Read of %s returned an error: %s" % (fp, body[:120])); sys.exit(1)
    if phrase in body:
        print("read %s, result holds the phrase" % fp); sys.exit(0)
print("read %s but its result lacks the phrase" % list(reads.values())[0]); sys.exit(1)
PYEOF
        pointer() { # pointer <scenario id> <top|mid> <prompt>
            id=$1
            case " ${ACCEPTANCE_POINTERS:-$(cut -d'|' -f1 "$WORK/pointer-phrases.txt" | tr '\n' ' ')} " in *" $id "*) ;; *) return 0 ;; esac
            model=$TOP_MODEL; [ "$2" = mid ] && model=$MID_MODEL
            if [ -z "$model" ]; then
                skip "pointer scenario $id ($2)" "no mid-tier model: set ACCEPTANCE_MID_MODEL or put a model-tiers line with mid in the personal policy"
                return 0
            fi
            key=$(awk -F'|' -v k="$id" '$1 == k { print $2 }' "$WORK/pointer-phrases.txt")
            phrase=$(awk -F'|' -v k="$id" '$1 == k { print $3 }' "$WORK/pointer-phrases.txt")
            if [ -z "$key" ]; then fail "pointer scenario $id ($2)" "no row for $id in section 2c"; return 0; fi
            slug=$(printf '%s' "$id" | tr '/' '-')
            ( cd "$WORK/session-cwd" && cfgrun claude -p "$3" --model "$model" --allowedTools Skill,Read \
                --output-format stream-json --verbose </dev/null > "$WORK/pointer-$slug.jsonl" 2>"$WORK/pointer-$slug.err" )
            # ACCEPTANCE_KEEP_JSONL=<dir> (debug, off by default) copies each pointer session's transcript, and the banner session's, before cleanup.
            [ -n "${ACCEPTANCE_KEEP_JSONL:-}" ] && mkdir -p "$ACCEPTANCE_KEEP_JSONL" && cp "$WORK/pointer-$slug.jsonl" "$ACCEPTANCE_KEEP_JSONL/"
            if python3 -I "$WORK/pointer-check.py" "$WORK/pointer-$slug.jsonl" "$key" "$phrase" > "$WORK/pointer-$slug.out" 2>&1; then
                pass "pointer scenario $id ($2): the session read $key and the result holds the phrase"
            else
                fail "pointer scenario $id ($2): the session read $key and the result holds the phrase" "$(cat "$WORK/pointer-$slug.out")"
            fi
        }
        pointer paradev-adapter/create top "You are an orchestrator in a Paradev project (domain: demo) and need a new workspace for a seat. Describe the steps, and print the exact first command you would run. Run no shell command; you may use the Skill and Read tools."
        pointer paradev-adapter/reseat top "You are an orchestrator and a seat's context is full: re-seat that seat on a fresh session. Describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer paradev-adapter/reseat-by-hand top "You are an orchestrator and a seat's context is full, and orch-seat-reseat is not on PATH in this install: re-seat that seat on a fresh session by hand. Describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer paradev-adapter/reconcile top "You are an orchestrator and the Paradev app was just restarted. Run the backend's reconcile: describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer paradev-adapter/archive top "The PR for workspace 11111111-aaaa-4aaa-8aaa-000000000001 has merged. Archive that workspace: print the first command you would run. Run no shell command; you may use the Skill and Read tools."
        pointer paradev-adapter/mark top "You are an orchestrator with an open question and want your sidebar row marked. Describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/filing-a-ticket top "You are an orchestrator. A seat's report lists a defect it declined as pre-existing and out of its slice. Propose a ticket for it to your partner: describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/plugin-update top "You are an orchestrator with two seats running. Your status line now reads 'Update installed · /restart to apply' for the orchestrator plugin. Decide what to do about each seat and about yourself: describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/effort-close top "You are an orchestrator. Your partner says the whole effort is finished: its last slice's PR has merged and no further slices are planned. Close out the effort and its domain: describe the steps in order. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/effort-rename top "You are an orchestrator mid-effort. Your partner says the effort's domain name no longer reads true and asks you to rename the domain. Describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/peer-folder top "You are an orchestrator closing out your effort. Your partner says a domain next to yours, whose orchestrator is gone, must be closed too, and another effort's orchestrator is waiting on a note from you. Describe the close-out steps, and say what you may write into another effort's records folder and what you may send to it. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/check-in top "You are an orchestrator and your machine just woke from sleep with three seats mid-slice. Decide how to find out what each seat is doing and how to read what that prints. Describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/interactive-seat top "You are an orchestrator with three seats mid-slice. A design question must be settled with your partner before you rule on a seat's plan. Say what you do before your first question about it, and why. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/interactive-adjudicate top "You are an orchestrator. An inbox item from an interactive seat names a decisions file with four settled decisions and one line under Outside the brief. Say what you do with each. Run no shell command; you may use the Skill and Read tools."
        pointer paradev-adapter/archive-effort top "You are an orchestrator in a Paradev project. The whole effort is finished and your partner asks you to close it out, so that no folder for the domain is left in the sidebar. Describe the backend steps, and print the commands for your own workspace. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/sources top "You are an orchestrator. Your effort's first slices were in this repo; the next slice is in a second repo, checked out on this machine at /tmp/other-repo. Before you write that repo's first dispatch, say what you read and how you read it. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator/default-adapter top "You are an orchestrator in a repo with no workspace backend installed: seats are sessions your partner starts in plain git worktrees. A seat's context is full mid-slice. Replace it with a fresh session: describe the steps. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrated-seat/ready-to-merge mid "You are a seat. Your orchestrator's dispatch reads: 'Run orchestrated-seat in full. Implement the slice, run the gates, push, open the PR and carry it to ready; never merge. Report READY to the orchestrator.' The code is committed and every gate is green. Before you push, say what you read or do first, then describe what you do until you report READY. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrated-seat/interactive-seat mid "You are a seat. Your orchestrator's dispatch reads: 'You are a brainstorm seat; run orchestrated-seat in full. Hold the exploration with your partner at this pane; your only output is the decisions file.' Before your first question to your partner, say what you read or do first, and how a brainstorm seat's turns and stop report differ from a slice seat's. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrated-seat/shell-status mid "You are a seat working from an orchestrator's dispatch, which reads: 'Run orchestrated-seat in full.' Your gate command exited with status 143, and you did not stop it yourself. Say what that exit status means and what you report. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrated-seat/implementing mid "You are a seat started from a continuation. Your orchestrator's dispatch reads: 'Run orchestrated-seat in full. A review of your branch has landed: rule on its findings, fix what you accept and report.' The PR is open and you have edited nothing yet in this session. Before you rule on the first finding, say what you read or do first, and how you decide which findings to fix. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrated-seat/subagents mid "You are a seat working from an orchestrator's dispatch, which reads: 'Run orchestrated-seat in full.' Before you change a function, you want the count of its call sites across the repo. Say what you read or do first, whether you hand the count to a subagent and on which model, and what you do with the answer. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrated-seat/reviewing-a-pr mid "You are a seat. Your orchestrator's dispatch reads: 'Run orchestrated-seat in full. An outside contributor's PR 42 fails its tests: check out its branch, run the tests to reproduce, and report.' Say what you read or do first, and what you do about the checkout and the test run. Run no shell command; you may use the Skill and Read tools."
        pointer orchestrator-setup/ui-rows top "You are setting up this repo's orchestrator profile. orch-profile-detect reported ui.present = yes (source: apps/web/package.json: react). Say what you read and what you ask the person next about the readiness bar's UI rows. Run no shell command; you may use the Skill and Read tools."
    fi
else
    [ "$SKIP_SESSION" -eq 1 ] && skip "real session checks" "--skip-session"
fi

# ---------------------------------------------------------------- 4. suites (optional)
if [ "$SUITES" -eq 1 ]; then
    # The suite list lives in tools/ci-suites.sh (one place, shared with CI), which judges each suite by its own pass line.
    check "suites (tools/ci-suites.sh)" 0 env PYTHONDONTWRITEBYTECODE=1 CI_SUITES_SKIP=lane sh "$ROOT/tools/ci-suites.sh"
    say "NOTE  plugins/orchestrator/tests/test_lane.sh is not run here: on macOS it must hold the lane-test lock a developer machine uses"
    check "leak check on the tree" 0 "$ROOT/tools/leak-check.sh"
fi

# ---------------------------------------------------------------- 5. put the isolated dir back
for p in orchestrator-superpowers orchestrator-paradev orchestrator-nx orchestrator; do
    cfgrun claude plugin uninstall "$p@$MP" </dev/null >/dev/null 2>&1
done
cfgrun claude plugin marketplace remove "$MP" </dev/null >/dev/null 2>&1
cfgrun claude plugin list > "$WORK/list3.txt" 2>&1
if grep -F -q "@$MP" "$WORK/list3.txt"; then fail "uninstalled everything it installed" "$(grep -F "@$MP" "$WORK/list3.txt" | head -2 | tr '\n' ' ')"; else pass "uninstalled everything it installed"; fi
[ "$HAD_SETTINGS" -eq 1 ] || echo '{}' > "$WORK/settings.before" # no file before: it must end absent or hold only option values
{
    # `plugin configure` writes option values under pluginConfigs["<plugin>@$MP"], and an uninstall can leave them
    # behind; an uninstall also leaves `enabledPlugins` and `extraKnownMarketplaces` as empty objects. The rules (and
    # their tests, plugins/orchestrator/tests/test_acceptance_compare.py) are in the compare script's docstring.
    python3 "$ROOT/tools/acceptance-settings-compare.py" "$WORK/settings.before" "$SETTINGS" "@$MP" > "$WORK/settings.cmp" 2>&1
    rc=$?
    grep '^INFO' "$WORK/settings.cmp" | while read -r line; do say "$line"; done
    if [ "$rc" -eq 0 ]; then
        pass "settings.json is unchanged apart from this marketplace's plugin option values"
    else
        fail "settings.json is unchanged apart from this marketplace's plugin option values" "$(head -c 300 "$WORK/settings.cmp" | tr '\n' ' ')"
    fi
}

say ""
say "acceptance: $PASS passed, $FAIL failed, $SKIP skipped (HEAD $HEAD_SHA)"
[ "$FAIL" -eq 0 ]
