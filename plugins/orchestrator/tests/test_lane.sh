#!/bin/sh
# Tests for orch-lane and orch-nx-lane. Run: sh plugins/orchestrator/tests/test_lane.sh
# Needs `ps` (procps on Linux). Fake processes are symlinks to `sh` (a copied system binary is killed on macOS), so they show up under the name a probe matches.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
LANE=${ORCH_LANE_UNDER_TEST:-"$HERE/../bin/orch-lane"}  # override: run this suite against another copy (red runs)
NXLANE="$HERE/../../orchestrator-nx/bin/orch-nx-lane"
TMP=$(mktemp -d)
FAKES="$TMP/fakes"
mkdir -p "$FAKES"
export ORCH_LANE_DIR="$TMP/locks"
export ORCH_LANE_POLL=0.2
export PATH="$HERE/../bin:$HERE/../../orchestrator-nx/bin:$PATH"
# The lane's own settings, as a session's environment may set them: a check that wants one sets it for its own call.
unset ORCH_NX_LANE_TARGETS ORCH_NX_LANE_SLOTS
FAILS=0
CASES=0
SKIPS=0
PIDS=""

cleanup() {
    for p in $PIDS; do kill "$p" 2>/dev/null; done
    rm -rf "$TMP"
}
trap cleanup EXIT

fail() { FAILS=$((FAILS + 1)); echo "FAIL: $*"; }
skip() { SKIPS=$((SKIPS + 1)); echo "SKIP: $*"; }
expect() { # expect <label> <want rc> <got rc>
    CASES=$((CASES + 1))
    [ "$2" = "$3" ] || fail "$1: exit $3, wanted $2"
}
contains() { # contains <label> <haystack> <needle>
    CASES=$((CASES + 1))
    case $2 in *"$3"*) ;; *) fail "$1: expected '$3' in: $2" ;; esac
}
lacks() {
    CASES=$((CASES + 1))
    case $2 in *"$3"*) fail "$1: did not expect '$3' in: $2" ;; *) ;; esac
}

# start_fake <name> <seconds> [extra args]: a long-lived process whose executable is called <name>.
start_fake() {
    name=$1; secs=$2; shift 2
    [ -e "$FAKES/$name" ] || ln -s "$(command -v sh)" "$FAKES/$name"
    "$FAKES/$name" -c "sleep $secs; :" "$@" >/dev/null 2>&1 &
    PIDS="$PIDS $!"
    LAST=$!
    sleep 0.4
}
stop_fake() { kill "$1" 2>/dev/null; wait "$1" 2>/dev/null; sleep 0.3; }

# --- busy: positive and negative controls ---------------------------------------------------------------------
sh "$LANE" busy --match lanefake >/dev/null 2>&1
expect "free when nothing matches" 1 $?

start_fake lanefake 30
OUT=$(sh "$LANE" busy --match lanefake 2>&1); RC=$?
expect "busy when a process matches (positive control)" 0 "$RC"
contains "busy prints the matched pid" "$OUT" "$LAST"
contains "busy prints the matched argv" "$OUT" "lanefake"
stop_fake "$LAST"
sh "$LANE" busy --match lanefake >/dev/null 2>&1
expect "free again after it exits" 1 $?

# --- it never matches itself, its parent shell, or a grep ------------------------------------------------------
ln -s "$(command -v sh)" "$FAKES/laneself"
"$FAKES/laneself" "$LANE" busy --match laneself >/dev/null 2>&1
expect "a probe that would match itself is free" 1 $?
"$FAKES/laneself" -c "sh '$LANE' busy --match laneself" >/dev/null 2>&1
expect "its parent shell is not a match" 1 $?
"$FAKES/laneself" -c "sh '$LANE' busy --match laneself; exit \$?" >/dev/null 2>&1
expect "its parent shell is not a match (explicit exit)" 1 $?

for g in grep ugrep rg; do
    start_fake "$g" 30
    sh "$LANE" busy --match "$g" >/dev/null 2>&1
    expect "a long-lived $g is never a match" 1 $?
    stop_fake "$LAST"
done
start_fake lanefake 30
sh "$LANE" busy --match lanefake >/dev/null 2>&1
expect "control: the same shape under another name is busy" 0 $?
stop_fake "$LAST"

# --- excludes -----------------------------------------------------------------------------------------------
# The Nx lane matches `node`, and a dev machine runs real node processes, so these cases read a fake process table
# through a `ps` wrapper instead of the live one.
REAL_PS=$(command -v ps)
mkdir -p "$TMP/psbin"
# The command-name listing (-o pid=,comm=) reads ps-comm when a case set one, else the same table. ps-fail makes the
# listings fail.
cat > "$TMP/psbin/ps" <<PSEOF
#!/bin/sh
case "\$*" in
    *-A*) [ -e "$TMP/ps-fail" ] && exit 1
        case "\$*" in *comm=*) [ -s "$TMP/ps-comm" ] && exec cat "$TMP/ps-comm" ;; esac
        cat "$TMP/ps-table" ;;
    *) exec "$REAL_PS" "\$@" ;;
esac
PSEOF
chmod +x "$TMP/psbin/ps"
# A holder's cwd: a fake pid has none, so these cases read a fake /proc ($TMP/proc, through the test seam) and a fake
# lsof that prints lsof-out when a case set one and otherwise fails. It never runs the real lsof, so a real process
# that happens to have pid 9001 cannot decide a case.
mkdir -p "$TMP/proc"
cat > "$TMP/psbin/lsof" <<LSOFEOF
#!/bin/sh
case "\$*" in
    *-iTCP:*) [ -e "$TMP/lsof-fail" ] && exit 2
        [ -e "$TMP/lsof-warn" ] && { echo "lsof: WARNING: can't read the socket table" >&2; exit 1; }
        p=\$(printf '%s' "\$*" | sed -n 's/.*-iTCP:\([0-9]*\).*/\1/p')
        out=\$(awk -v p="\$p" '\$1 == p { print "p" \$2 }' "$TMP/lsof-ports" 2>/dev/null)
        [ -n "\$out" ] && { echo "\$out"; exit 0; }
        exit 1 ;;
esac
[ -s "$TMP/lsof-out" ] && exec cat "$TMP/lsof-out"
exit 1
LSOFEOF
chmod +x "$TMP/psbin/lsof"
nx() { # nx <table line>... ; runs nothing, only sets the fake table
    : > "$TMP/ps-table"
    : > "$TMP/ps-comm"
    for l in "$@"; do echo "$l" >> "$TMP/ps-table"; done
}
nxlane() { ORCH_LANE_TEST_PROC="$TMP/proc" PATH="$TMP/psbin:$PATH" sh "$NXLANE" "$@"; }

nx "9001 1 /bin/zsh -l"
nxlane busy >/dev/null 2>&1
expect "nx lane free when no node runs" 1 $?
nx "9001 1 /usr/local/bin/node /w/node_modules/nx/bin/nx.js build app"
OUT=$(nxlane busy 2>&1); RC=$?
expect "nx lane: a real node process is busy (positive control)" 0 "$RC"
contains "nx lane prints the match" "$OUT" "9001"
contains "nx lane prints the argv" "$OUT" "nx.js build"
for ex in "/usr/local/bin/node /w/node_modules/nx/src/daemon/server/start.js" "/usr/local/bin/node /w/node_modules/.bin/nx-mcp" \
    "/usr/local/bin/node /w/node_modules/.bin/nx mcp" "/usr/local/bin/node /w/node_modules/.bin/vite serve" \
    "/usr/local/bin/node /w/node_modules/.bin/nx serve web"; do
    nx "9001 1 $ex"
    nxlane busy >/dev/null 2>&1
    expect "nx lane excludes: $ex" 1 $?
done
nx "9001 1 /usr/local/bin/node /w/node_modules/.bin/nx build some-holder"
nxlane busy >/dev/null 2>&1
expect "control: an nx build is busy" 0 $?
nxlane busy --exclude some-holder >/dev/null 2>&1
expect "nx lane takes extra excludes" 1 $?
nx "9001 1 /usr/local/bin/node /w/node_modules/.bin/nx serve web" "9002 1 /usr/local/bin/node /w/node_modules/.bin/nx build app"
nxlane busy >/dev/null 2>&1
expect "an excluded serve does not hide a real holder" 0 $?

# The allow-list: a run holds when one of its targets is listed (build, format, lint, test, typecheck), whatever the
# project or a path is called, and a dev server of any name reads free. The rows put the word serve where a project, a
# path, a configuration or a target goes, beside argvs that do not run nx. Read by the fake pid, which is the only
# line in the table, so a real node process on this machine cannot decide the case.
listed() { # listed <label> <table line>: the fake pid 9001 is printed by busy
    nx "$2"
    contains "$1" "$(nxlane busy 2>&1)" "9001 "
}
hidden() { # hidden <label> <table line>: the fake pid 9001 is not printed by busy, and busy reads free
    nx "$2"
    hidden_check "$1"
}
# A failed check prints no pid either (it reads busy), so a hidden case also needs busy's exit 1: free.
hidden_check() {
    HOUT=$(nxlane busy 2>&1); HRC=$?
    lacks "$1" "$HOUT" "9001 "
    expect "$1 (busy reads free)" 1 "$HRC"
}
N="/usr/local/bin/node /w/node_modules"
listed "control: a plain nx build is listed" "9001 1 $N/nx/bin/nx.js build app"
listed "nx build serve-utils is a lane user" "9001 1 $N/nx/bin/nx.js build serve-utils"
listed "nx build my-serve is a lane user" "9001 1 $N/nx/bin/nx.js build my-serve"
listed "nx build serve_utils is a lane user" "9001 1 $N/nx/bin/nx.js build serve_utils"
listed "nx test app-serve2 is a lane user" "9001 1 $N/nx/bin/nx.js test app-serve2"
listed "a build in a repo under a directory called serve" "9001 1 /usr/local/bin/node /code/serve/node_modules/.bin/nx build app"
listed "a build with --outputPath=dist/serve" "9001 1 $N/.bin/nx build web --outputPath=dist/serve"
listed "nx run-many -t build,serve is a lane user" "9001 1 $N/.bin/nx run-many -t build,serve"
# a non-ASCII letter on either side: not an edge, and the macOS awk must not abort on it (an abort reads as free)
listed "a word ending in a non-ASCII letter is not serve" "9001 1 $N/.bin/nx build serveé"
listed "a word starting with a non-ASCII letter is not serve" "9001 1 $N/.bin/nx build éserve app"
hidden "not nx: node serve.js does not name nx" "9001 1 /usr/local/bin/node serve.js"
hidden "still excluded: nx serve" "9001 1 $N/.bin/nx serve web"
hidden "still excluded: nx.js serve" "9001 1 $N/nx/bin/nx.js serve web"
hidden "still excluded: nx run web:serve" "9001 1 $N/.bin/nx run web:serve"
hidden "still excluded: nx run web:serve:development" "9001 1 $N/.bin/nx run web:serve:development"
hidden "still excluded: nx run serve-utils:serve (a later whole word counts)" "9001 1 $N/.bin/nx run serve-utils:serve"
hidden "still excluded: nx run-many -t serve" "9001 1 $N/.bin/nx run-many -t serve"
hidden "still excluded: vite serve" "9001 1 $N/.bin/vite serve"
hidden "still excluded: nx serve-static" "9001 1 $N/.bin/nx serve-static web"
hidden "excluded: nx run web:serve-static" "9001 1 $N/.bin/nx run web:serve-static"
hidden "still excluded: the nx daemon" "9001 1 $N/nx/src/daemon/server/start.js"
hidden "still excluded: nx-mcp" "9001 1 $N/.bin/nx-mcp"
hidden "still excluded: the nx-mcp package" "9001 1 $N/nx-mcp/dist/index.js"
hidden "still excluded: nx mcp" "9001 1 $N/.bin/nx mcp"
hidden "allow-list: --target=serve names no listed target" "9001 1 $N/.bin/nx run-many --target=serve"
listed "control: --target=lint is listed" "9001 1 $N/.bin/nx run-many --target=lint"
hidden "not nx: the npm serve package" "9001 1 /usr/local/bin/node /usr/local/lib/node_modules/serve/build/main.js"
# an extra --exclude a user passes stays a plain substring, as busy's advice says
nx "9001 1 $N/.bin/nx build some-holder"
lacks "a user's --exclude is a substring" "$(nxlane busy --exclude holder 2>&1)" "9001 "
contains "control: without it some-holder is listed" "$(nxlane busy 2>&1)" "9001 "

# A listed target holds wherever `serve` also appears: as a project name, a configuration or another of several targets.
listed "a project called serve: nx build serve" "9001 1 $N/.bin/nx build serve"
listed "a project called serve: nx build serve --prod" "9001 1 $N/.bin/nx build serve --prod"
listed "a project called serve: nx run serve:build" "9001 1 $N/.bin/nx run serve:build"
listed "a project called serve: nx serve:build" "9001 1 $N/.bin/nx serve:build"
listed "a configuration called serve: nx run web:build:serve" "9001 1 $N/.bin/nx run web:build:serve"
listed "an argument serve: nx test app --testPathPattern serve" "9001 1 $N/.bin/nx test app --testPathPattern serve"
listed "nx run-many -t build serve runs a build" "9001 1 $N/.bin/nx run-many -t build serve"
listed "nx run-many -t serve build runs a build" "9001 1 $N/.bin/nx run-many -t serve build"
listed "nx run-many -t serve,lint runs a lint" "9001 1 $N/.bin/nx run-many -t serve,lint"
listed "control: nx build mcp is a lane user" "9001 1 $N/.bin/nx build mcp"
hidden "still excluded: npx nx serve" "9001 1 /usr/local/bin/node /usr/local/bin/npx nx serve web"
hidden "still excluded: npm run serve" "9001 1 /usr/local/bin/node /usr/local/bin/npm run serve"
hidden "still excluded: a script's serve command" "9001 1 /usr/local/bin/node /w/server.js serve"
hidden "still excluded: ng serve" "9001 1 $N/.bin/ng serve --port 4200"
hidden "still excluded: node flags before the script" "9001 1 /usr/local/bin/node --max-old-space-size=4096 $N/.bin/nx serve web"
hidden "still excluded: nx run-many -t serve -p web" "9001 1 $N/.bin/nx run-many -t serve -p web"
hidden "still excluded: nx run-many --targets serve" "9001 1 $N/.bin/nx run-many --targets serve"
hidden "still excluded: nx run @org/web:serve" "9001 1 $N/.bin/nx run @org/web:serve"
listed "an option's value ending in :serve is not a target" "9001 1 $N/.bin/nx build app --config=x:serve"
# the daemon and nx-mcp name no nx word; a project or path called nx-mcp does not stop a build holding
listed "a build in a repo under nx-mcp-playground" "9001 1 /usr/local/bin/node /code/nx-mcp-playground/node_modules/.bin/nx build app"
listed "a project called nx-mcp-server" "9001 1 $N/.bin/nx build nx-mcp-server"
listed "a project called nx-mcp" "9001 1 $N/.bin/nx build nx-mcp"
listed "an output path ending in nx-mcp" "9001 1 $N/.bin/nx build nx-mcp --outputPath=dist/apps/nx-mcp"
listed "a project called mcp-utils: nx mcp-utils:build" "9001 1 $N/.bin/nx mcp-utils:build"
listed "a test file under nx/src/daemon" "9001 1 /usr/local/bin/node /code/nx/node_modules/.bin/nx test nx --testFile=packages/nx/src/daemon/cache.spec.ts"
hidden "still excluded: the nx daemon under pnpm" "9001 1 /usr/local/bin/node /w/node_modules/.pnpm/nx@21.4.1/node_modules/nx/src/daemon/server/start.js"
hidden "still excluded: nx-mcp from the npx cache" "9001 1 /usr/local/bin/node /h/.npm/_npx/9c5993e98c3546e3/node_modules/.bin/nx-mcp"
hidden "still excluded: nx-mcp with arguments" "9001 1 $N/.bin/nx-mcp /w --transport sse"
hidden "nx mcp through nx.js" "9001 1 $N/nx/bin/nx.js mcp"
# Nx's own commands (show, graph, report, --version) name no listed target, so they read free; every nx word in the argv
# starts a run that is judged, so a listed target anywhere in it keeps the holder listed.
hidden "read-only: nx dep-graph (an alias of graph)" "9001 1 $N/.bin/nx dep-graph"
hidden "read-only: two read-only commands in one argv" "9001 1 /usr/local/bin/node /w/run.js nx show projects; nx graph --file=g.json"
listed "a task after a read-only command in one argv" "9001 1 /usr/local/bin/node /w/run.js nx show projects; nx build web"
listed "a read-only command after a task in one argv" "9001 1 /usr/local/bin/node /w/run.js nx build web; nx show projects"
hidden "allow-list: a trailing bare nx runs nothing" "9001 1 $N/.bin/nx show projects nx"
hidden "allow-list: options alone run nothing" "9001 1 $N/.bin/nx --version --foo"
hidden "allow-list: an option value ending in nx is not a run" "9001 1 $N/.bin/nx show projects --out=dist/nx"
# a task glued to a shell boundary or quoted is still a run of its own
listed "a task glued after a read-only command: ;nx build" "9001 1 /usr/local/bin/node /w/run.js nx show projects;nx build web"
listed "a task glued in a substitution: \$(nx build)" "9001 1 /usr/local/bin/node /w/run.js nx show projects \$(nx build web)"
listed "a task glued in a quote: \"nx build" "9001 1 /usr/local/bin/node /w/run.js nx show projects; sh -c \"nx build web\""
hidden "allow-list: a Windows shim (nx.cmd) is not run here" "9001 1 /usr/local/bin/node /w/run.js nx show projects; nx.cmd build web"
hidden "read-only with a redirection" "9001 1 $N/.bin/nx show projects 2>&1"
hidden "read-only: nx show projects" "9001 1 $N/.bin/nx show projects"
hidden "read-only: nx show projects --affected" "9001 1 $N/.bin/nx show projects --affected --json"
hidden "read-only: nx.js show project web" "9001 1 $N/nx/bin/nx.js show project web"
hidden "read-only: pnpm exec nx graph --file" "9001 1 /usr/local/bin/node /usr/local/bin/pnpm exec nx graph --file=g.json"
hidden "read-only: a bare nx graph serves a page" "9001 1 $N/.bin/nx graph"
hidden "read-only: nx report" "9001 1 $N/.bin/nx report"
hidden "read-only: nx --version" "9001 1 $N/.bin/nx --version"
hidden "read-only: nx@<version> show" "9001 1 /usr/local/bin/node /h/.npm/_npx/9c5993e98c3546e3/node_modules/.bin/nx@20.3.0 show projects"
listed "a task named show: nx run show:build" "9001 1 $N/.bin/nx run show:build"
hidden "allow-list: a target named show is off the list" "9001 1 $N/.bin/nx run web:show"
listed "a project named graph: nx build graph" "9001 1 $N/.bin/nx build graph"
listed "a project named show: nx build show" "9001 1 $N/.bin/nx build show"
hidden "allow-list: nx run-many -t show is off the list" "9001 1 $N/.bin/nx run-many -t show"
hidden "allow-list: nx affected -t graph is off the list" "9001 1 $N/.bin/nx affected -t graph"
listed "nx build --version is a task run" "9001 1 $N/.bin/nx build --version"
listed "a project called show-utils" "9001 1 $N/.bin/nx build show-utils"
hidden "allow-list: a target called graphql is off the list" "9001 1 $N/.bin/nx graphql app"
hidden "allow-list: an option before a free command" "9001 1 $N/.bin/nx --verbose show projects"
listed "control: an option before a listed target" "9001 1 $N/.bin/nx --verbose build web"
nx "9001 1 $N/.bin/nx show projects" "9002 1 $N/.bin/nx build app"
nxlane busy >/dev/null 2>&1
expect "an excluded read-only command does not hide a real holder" 0 $?
hidden "still excluded: npx nx mcp" "9001 1 /usr/local/bin/node /usr/local/bin/npx nx mcp"
# these argvs do not name nx, so they are not lane users (before the positive match they were listed)
hidden "not nx: serve as an option's value" "9001 1 /usr/local/bin/node /w/tool.js --mode serve"
hidden "not nx: a tool's serve run by its bare name under pnpm" "9001 1 /usr/local/bin/node /usr/local/bin/pnpm webpack serve"
hidden "not nx: the same under pnpm exec" "9001 1 /usr/local/bin/node /usr/local/bin/pnpm exec webpack serve"
hidden "not nx: a daemon script outside node_modules" "9001 1 /usr/local/bin/node /code/nx/dist/packages/nx/src/daemon/server/start.js"
hidden "not nx: a script in a directory called nx-mcp" "9001 1 /usr/local/bin/node /opt/tools/nx-mcp/main.js"
# npm sets its title to `npm exec ...`: the process matches by its command name, as on a real machine
hidden_comm() { # hidden_comm <label> <table line> <comm>: as hidden, with pid 9001's command name set
    nx "$2"
    echo "9001 $3" > "$TMP/ps-comm"
    hidden_check "$1"
}
hidden_comm "still excluded: npm exec nx-mcp@latest" "9001 1 npm exec nx-mcp@latest  " /usr/local/bin/node
hidden_comm "still excluded: npx -y nx-mcp" "9001 1 npm exec -y nx-mcp  " /usr/local/bin/node
nx "9001 1 npm exec nx build app  "
echo "9001 /usr/local/bin/node" > "$TMP/ps-comm"
contains "control: a process seen by its command name is listed" "$(nxlane busy 2>&1)" "9001 "

# --- the nx lane counts a node process only when its argv names nx ---------------------------------------------
# Each launcher form as ps showed it on a real machine for a fake nx package run under pnpm 12, npm 11 and yarn 1:
# the launcher (pnpm, yarn) names nx, and the node process it starts runs .bin/nx or nx/bin/nx.js.
H=/h/.nvm/versions/node/v24/bin
listed_comm() { # listed_comm <label> <table line> <comm>: as listed, with pid 9001's command name set
    nx "$2"
    echo "9001 $3" > "$TMP/ps-comm"
    contains "$1" "$(nxlane busy 2>&1)" "9001 "
}
listed "launcher: pnpm nx" "9001 1 node $H/pnpm nx build app"
listed "launcher: pnpm exec nx" "9001 1 node $H/pnpm exec nx build app"
listed "launcher: yarn nx" "9001 1 node $H/yarn nx build app"
listed "launcher: pnpm dlx nx@<version>" "9001 1 node $H/pnpm dlx nx@22.7.1 build app"
listed "nx under pnpm: .bin/../.pnpm/nx@<v>/node_modules/nx/bin/nx.js" "9001 1 node /w/node_modules/.bin/../.pnpm/nx@21.4.1/node_modules/nx/bin/nx.js build app"
listed "nx under pnpm exec, by a relative path" "9001 1 node ./node_modules/.bin/../nx/bin/nx.js build client"
listed "nx under npx, npm exec or yarn: node_modules/.bin/nx" "9001 1 node /w/node_modules/.bin/nx build app"
listed "nx under yarn: node by its full path" "9001 1 $H/node /w/node_modules/.bin/nx build app"
listed "node node_modules/nx/bin/nx.js" "9001 1 node node_modules/nx/bin/nx.js build app"
listed "a global nx" "9001 1 node $H/nx build app"
listed "nx from the npx cache" "9001 1 node /h/.npm/_npx/0a1b2c/node_modules/.bin/nx build app"
listed "a worktree path with a space in it" "9001 1 node /h/My Projects/w/node_modules/.bin/nx build app"
listed "node options before the script" "9001 1 node --max-old-space-size=8192 /w/node_modules/.bin/nx affected -t test"
listed_comm "npm's title, when ps reads its command name as node" "9001 1 npm exec nx build app  " /usr/local/bin/node
listed_comm "npm's title with a version: npm exec -y nx@latest" "9001 1 npm exec -y nx@latest build app  " /usr/local/bin/node
# on macOS ps reads npx's command name as its title, so npx's own process is not node; its nx child is listed above
nx "9001 1 npm exec nx build app  "
echo "9001 npm exec nx buil" > "$TMP/ps-comm"
hidden_check "npx's own process, titled by npm, is not a node process"

# The long-lived holders a real machine showed with no Nx task running: none names nx, so the lane is free.
hidden "not nx: an Nx plugin worker" "9001 1 $H/node /w/node_modules/.pnpm/nx@21.4.1_x/node_modules/nx/src/project-graph/plugins/isolation/plugin-worker /var/folders/x/T/plugin40249-0.sock"
hidden "not nx: a plugin worker run as a .js" "9001 1 node /w/node_modules/nx/src/project-graph/plugins/isolation/plugin-worker.js /tmp/plugin1-0.sock"
hidden "not nx: an MCP server from the npx cache" "9001 1 node /h/.npm/_npx/0a1b2c/node_modules/.bin/some-mcp-server"
hidden "not nx: a Playwright MCP launcher" "9001 1 node $H/pnpm dlx @playwright/mcp@latest --ignore-https-errors"
hidden "not nx: a Playwright MCP server" "9001 1 node /h/Library/Caches/pnpm/dlx/0a1b2c/node_modules/.bin/../@playwright/mcp/cli.js --ignore-https-errors"
hidden "not nx: a vite dev server" "9001 1 node /w/node_modules/.bin/../vite/bin/vite.js --port 4300 --strictPort"
hidden "not nx: tsc --watch" "9001 1 node /w/api/node_modules/.bin/../typescript/bin/tsc --build tsconfig.app.json --watch --preserveWatchOutput"
hidden "not nx: node --watch dist/main.js" "9001 1 node --watch dist/main.js"
hidden "not nx: node dist/main.js" "9001 1 $H/node dist/main.js"
hidden "a dev server's nx parent: nx.js serve" "9001 1 node ./node_modules/.bin/../nx/bin/nx.js serve client --port 4300 --strictPort"
hidden "a dev server's launcher: pnpm exec nx serve" "9001 1 node $H/pnpm exec nx serve client --port 4300 --strictPort"
hidden "a dev server's launcher: pnpm nx serve" "9001 1 node $H/pnpm nx serve web"
hidden "a dev server's launcher: pnpm dlx nx@<version> serve" "9001 1 node $H/pnpm dlx nx@22.7.1 serve web"
# what nx forks to run an executor (read from nx's source: fork.js gets the task id, run-executor.js no arguments)
hidden "not nx: the task fork under a dev server" "9001 1 node /w/node_modules/nx/src/tasks-runner/fork.js /tmp/nx-ipc.sock web:serve"
hidden "not nx: the executor child, whose argv names no target" "9001 1 node /w/node_modules/nx/bin/run-executor.js"
# all of them at once, as on the machine: free; and an nx build among them is the one holder listed
SEEN="9101 1 $H/node /w/node_modules/.pnpm/nx@21.4.1_x/node_modules/nx/src/project-graph/plugins/isolation/plugin-worker /var/folders/x/T/plugin1-0.sock
9102 1 node /h/.npm/_npx/0a1b2c/node_modules/.bin/some-mcp-server
9103 1 node $H/pnpm dlx @playwright/mcp@latest --ignore-https-errors
9104 1 node /h/Library/Caches/pnpm/dlx/0a1b2c/node_modules/.bin/../@playwright/mcp/cli.js --ignore-https-errors
9105 1 node $H/pnpm exec nx serve client --port 4300 --strictPort
9106 9105 node ./node_modules/.bin/../nx/bin/nx.js serve client --port 4300 --strictPort
9107 9106 node /w/node_modules/.bin/../vite/bin/vite.js --port 4300 --strictPort
9108 9106 node /w/api/node_modules/.bin/../typescript/bin/tsc --build tsconfig.app.json --watch --preserveWatchOutput
9109 9106 node --watch dist/main.js
9110 9109 $H/node dist/main.js
9111 1 node /w/node_modules/.pnpm/nx@21.4.1/node_modules/nx/src/daemon/server/start.js"
nx "$SEEN"
OUT=$(nxlane busy 2>&1); RC=$?
expect "the long-lived holders a machine shows with no Nx task: the lane is free" 1 "$RC"
lacks "the long-lived holders a machine shows with no Nx task: none is listed" "$OUT" "91"
nx "$SEEN" "9001 1 node $H/pnpm nx affected -t lint test"
OUT=$(nxlane busy 2>&1); RC=$?
expect "control: an nx run among them makes the lane busy" 0 "$RC"
contains "control: the nx run is listed" "$OUT" "9001 "
lacks "control: the long-lived holders are still not listed" "$OUT" "91"
# documented limit, pinned: what nx starts is not matched on its own (the nx process is alive for the whole run), so an
# orphaned worker that outlives it is not seen
hidden "limit: a task's own worker is not seen on its own" "9001 1 node /w/node_modules/jest-worker/build/workers/processChild.js"
# long-lived runs that name no listed target read free
hidden "allow-list: nx watch is free" "9001 1 node /w/node_modules/.bin/nx watch --all -- echo changed"
hidden "allow-list: a tool given a path ending in /nx is free" "9001 1 node /w/tool.js --root /w/packages/nx"
hidden "allow-list: a tool given a word nx is free" "9001 1 node /w/eslint --cache --rule nx"
hidden "allow-list: a dev server under another target name is free" "9001 1 node /w/node_modules/.bin/nx dev web"
hidden "allow-list: a dev server with an option before serve is free" "9001 1 node /w/node_modules/.bin/nx --verbose serve web"
hidden "allow-list: a Vite project's inferred preview is free" "9001 1 node /w/node_modules/.bin/nx preview web"
hidden "allow-list: storybook is free" "9001 1 node /w/node_modules/.bin/nx storybook ui"
listed "dash names: build-storybook holds" "9001 1 node /w/node_modules/.bin/nx build-storybook ui"
nx "9001 1 node /w/node_modules/.bin/nx e2e web"
hidden_check "allow-list: e2e is off the default list"
OUT=$(ORCH_NX_LANE_TARGETS=e2e nxlane busy 2>&1)
contains "the setting adds a target: e2e holds" "$OUT" "9001 "
contains "busy says why it holds" "$OUT" "target e2e"
nx "9001 1 node /w/node_modules/.bin/nx affected"
contains "fail safe: affected with no -t holds" "$(nxlane busy 2>&1)" "cannot be read"
# `serve` after a word other than nx no longer hides an nx build (`vite` and `run` served non-nx processes only)
listed "nx test vite serve is a lane user" "9001 1 $N/.bin/nx test vite serve"
listed "nx test run serve is a lane user" "9001 1 $N/.bin/nx test run serve"

# --- the holder's worktree: its cwd, from /proc, else lsof ----------------------------------------------------
nx "9001 1 $N/.bin/nx build app"
mkdir -p "$TMP/proc/9001"
ln -s /w/proc-tree "$TMP/proc/9001/cwd"
printf 'p9001\nfcwd\nn/w/lsof-tree\n' > "$TMP/lsof-out"
OUT=$(nxlane busy 2>&1)
contains "busy names the holder's cwd (from /proc)" "$OUT" "cwd /w/proc-tree"
lacks "busy reads /proc before lsof" "$OUT" "lsof-tree"
rm -f "$TMP/proc/9001/cwd"
OUT=$(nxlane busy 2>&1)
contains "busy names the holder's cwd (lsof, when /proc has none)" "$OUT" "cwd /w/lsof-tree"
contains "busy still prints the holder's pid and argv" "$OUT" "9001 $N/.bin/nx build app"
OUT=$(nxlane wait --timeout 1 2>&1); RC=$?
expect "wait times out on a holder" 124 "$RC"
contains "wait names the holder" "$OUT" "9001 "
contains "wait names the holder's cwd" "$OUT" "cwd /w/lsof-tree"
# ORCH_LANE_POLL=0.2 and --timeout 1: several polls, one note that it is waiting
expect "wait says it is waiting once, not on every poll" 1 "$(printf '%s\n' "$OUT" | grep -c "waiting for the lane")"
contains "wait says it timed out" "$OUT" "timed out"
OUT=$(nxlane run --timeout 1 -- echo STARTED 2>&1); RC=$?
expect "run times out on a holder" 124 "$RC"
contains "run names the holder's cwd" "$OUT" "cwd /w/lsof-tree"
lacks "run did not start its command" "$OUT" "STARTED"
: > "$TMP/lsof-out"
OUT=$(nxlane busy 2>&1); RC=$?
expect "no cwd to read: still busy" 0 "$RC"
contains "no cwd to read: the holder is still listed" "$OUT" "9001 "
lacks "no cwd to read: no cwd line" "$OUT" "cwd "
nx "9001 1 /bin/zsh -l"
OUT=$(nxlane wait --timeout 1 2>&1); RC=$?
expect "control: wait on a free lane" 0 "$RC"
lacks "control: wait on a free lane says nothing about waiting" "$OUT" "waiting for the lane"

# A failed process check must read as busy, never as free (fail closed).
nx "9001 1 /usr/local/bin/node /w/node_modules/.bin/nx build $(printf '\377')app"
contains "an argv that is not UTF-8 is still seen (no awk abort)" "$(nxlane busy 2>&1)" "9001 "
nx "9001 1 /bin/zsh $(printf '\377')"
nxlane busy >/dev/null 2>&1
expect "control: a stray non-UTF-8 argv does not make the lane busy" 1 $?
mkdir -p "$TMP/awkbin"
REAL_AWK=$(command -v awk)
cat > "$TMP/awkbin/awk" <<AWKEOF
#!/bin/sh
case "\$*" in *--orch-lane-argv--*) echo "awk: injected failure" >&2; exit 2 ;; esac
exec "$REAL_AWK" "\$@"
AWKEOF
chmod +x "$TMP/awkbin/awk"
# not `PATH=... nxlane`: a prefix assignment before a shell function persists in POSIX sh
nxlane_failing() { PATH="$TMP/awkbin:$TMP/psbin:$PATH" sh "$NXLANE" "$@"; }
nx "9001 1 /bin/zsh -l"
nxlane busy >/dev/null 2>&1
expect "control: free before the check fails" 1 $?
OUT=$(nxlane_failing busy 2>&1); RC=$?
expect "a failed process check: busy reads busy" 0 "$RC"
contains "a failed process check says so" "$OUT" "process check failed"
OUT=$(nxlane_failing wait --timeout 1 2>&1); RC=$?
expect "a failed process check: wait does not read free" 124 "$RC"
contains "a failed process check: wait says so" "$OUT" "process check failed"
lacks "a failed process check: wait does not pass awk's error through" "$OUT" "injected failure"
# ORCH_LANE_POLL=0.2 and --timeout 1: several polls, one note
expect "a failed process check: wait says so once, not on every poll" 1 "$(printf '%s\n' "$OUT" | grep -c "process check failed")"
OUT=$(nxlane_failing run --timeout 1 -- echo STARTED 2>&1); RC=$?
expect "a failed process check: run does not start" 124 "$RC"
lacks "a failed process check: the command did not run" "$OUT" "STARTED"
touch "$TMP/ps-fail"
nxlane busy >/dev/null 2>&1
expect "a failed ps: busy reads busy" 0 $?
nxlane wait --timeout 1 >/dev/null 2>&1
expect "a failed ps: wait does not read free" 124 $?
rm -f "$TMP/ps-fail"
nx
nxlane busy >/dev/null 2>&1
expect "a ps that lists nothing reads busy (it always lists at least itself)" 0 $?
nx "9001 1 /bin/zsh -l"
nxlane wait --timeout 1 >/dev/null 2>&1
expect "control: wait reads free once ps works" 0 $?

# the live lane helper, same exclude on a real process
start_fake lanenode 30 serve
sh "$LANE" busy --match lanenode --exclude " serve" >/dev/null 2>&1
expect "an excluded 'lanenode ... serve' is free (live)" 1 $?
OUT=$(sh "$LANE" busy --match lanenode 2>&1); RC=$?
expect "control: without the exclude it is busy (live)" 0 "$RC"
contains "busy names the false holder so a profile can exclude it" "$OUT" "serve"
sh "$LANE" busy --match lanenode --exclude-word serve >/dev/null 2>&1
expect "--exclude-word hides 'lanenode ... serve' (live)" 1 $?
sh "$LANE" busy --match lanenode --exclude-word serv >/dev/null 2>&1
expect "--exclude-word serv does not hide '... serve' (live)" 0 $?
sh "$LANE" busy --match lanenode --exclude-word lanenode >/dev/null 2>&1
expect "--exclude-word: a / joins a word, so ./fakes/lanenode is not the word lanenode (live)" 0 $?
sh "$LANE" busy --match lanenode --exclude-regex ' serve$' >/dev/null 2>&1
expect "--exclude-regex hides 'lanenode ... serve' (live)" 1 $?
sh "$LANE" busy --match lanenode --exclude-regex '^serve' >/dev/null 2>&1
expect "--exclude-regex is matched against the whole argv (live)" 0 $?
sh "$LANE" busy --match lanenode --exclude-regex '' >/dev/null 2>&1
expect "an empty --exclude-regex hides nothing (live)" 0 $?
stop_fake "$LAST"
sh "$LANE" busy --match lanenode --exclude-word >/dev/null 2>&1
expect "--exclude-word needs a value" 2 $?
sh "$LANE" busy --match lanenode --exclude-regex >/dev/null 2>&1
expect "--exclude-regex needs a value" 2 $?
OUT=$(sh "$LANE" busy --match lanenode --exclude-regex 'serve(' 2>&1); RC=$?
expect "an invalid --exclude-regex is a usage error" 2 "$RC"
contains "an invalid --exclude-regex is named" "$OUT" "not a valid regular expression"
contains "the error names --exclude-regex" "$OUT" "orch-lane: --exclude-regex is not"

# --- --match-regex: a process matched by --match counts only when its argv matches one --------------------------
start_fake lanefake 30
sh "$LANE" busy --match lanefake --match-regex 'sleep 30' >/dev/null 2>&1
expect "--match-regex: an argv that matches counts (live)" 0 $?
sh "$LANE" busy --match lanefake --match-regex 'no-such-word' >/dev/null 2>&1
expect "--match-regex: an argv that does not match is free (live)" 1 $?
sh "$LANE" busy --match lanefake --match-regex 'no-such-word' --match-regex 'sleep' >/dev/null 2>&1
expect "--match-regex: any one of several is enough (live)" 0 $?
sh "$LANE" busy --match lanefake --match-regex 'sleep' --exclude 'sleep 30' >/dev/null 2>&1
expect "--match-regex: the excludes still apply (live)" 1 $?
sh "$LANE" busy --match lanefake --match-regex '' >/dev/null 2>&1
expect "--match-regex: an empty one matches every argv (live)" 0 $?
sh "$LANE" busy --match lanefake --match-regex 'lanefake -c sleep' >/dev/null 2>&1
expect "--match-regex is matched against the whole argv (live)" 0 $?
env HAVE_POSITIVE=1 sh "$LANE" busy --match lanefake >/dev/null 2>&1
expect "an inherited HAVE_POSITIVE does not turn on the positive match (live)" 0 $?
stop_fake "$LAST"
OUT=$(sh "$LANE" busy --match-regex sleep 2>&1); RC=$?
expect "--match-regex without --match is a usage error" 2 "$RC"
contains "--match-regex without --match says so" "$OUT" "needs --match"
sh "$LANE" busy --match lanefake --match-regex >/dev/null 2>&1
expect "--match-regex needs a value" 2 $?
OUT=$(sh "$LANE" busy --match lanefake --match-regex 'nx(' 2>&1); RC=$?
expect "an invalid --match-regex is a usage error" 2 "$RC"
contains "an invalid --match-regex is named" "$OUT" "not a valid regular expression"
contains "the error names --match-regex" "$OUT" "orch-lane: --match-regex is not"

# --- a live holder's cwd: /proc on Linux, lsof on macOS --------------------------------------------------------
mkdir -p "$TMP/tree"
TREE=$(cd "$TMP/tree" && pwd -P)
[ -e "$FAKES/lanefake" ] || ln -s "$(command -v sh)" "$FAKES/lanefake"
( cd "$TMP/tree" && exec "$FAKES/lanefake" -c "sleep 30; :" ) >/dev/null 2>&1 &
LAST=$!
PIDS="$PIDS $LAST"
sleep 0.4
if [ -d /proc/self ] || command -v lsof >/dev/null 2>&1; then
    OUT=$(sh "$LANE" busy --match lanefake 2>&1)
    contains "busy names a live holder's cwd (live)" "$OUT" "cwd $TREE"
    OUT=$(sh "$LANE" wait --match lanefake --timeout 1 2>&1)
    contains "wait names a live holder's pid (live)" "$OUT" "$LAST "
    contains "wait names a live holder's cwd (live)" "$OUT" "cwd $TREE"
else
    skip "a live holder's cwd: neither /proc nor lsof on this machine"
fi
stop_fake "$LAST"

# --- --port: a lane is busy while a process listens on one of its TCP ports ---------------------------------------
# The probe is `lsof` (absent on the Linux CI image), so these cases use the fake lsof in $TMP/psbin: it reads
# $TMP/lsof-ports ("<port> <pid>" lines), fails when $TMP/lsof-fail exists, and reads the fake ps table for the argv.
portlane() { ORCH_LANE_TEST_PROC="$TMP/proc" PATH="$TMP/psbin:$PATH" sh "$LANE" "$@"; }
listen() { : > "$TMP/lsof-ports"; for l in "$@"; do echo "$l" >> "$TMP/lsof-ports"; done; }
rm -f "$TMP/lsof-out" "$TMP/lsof-fail"
mkdir -p "$TMP/proc/9101"
ln -s /w/port-tree "$TMP/proc/9101/cwd"
nx "9001 1 /bin/zsh -l" "9101 1 /usr/bin/devsrv --listen 5555"
listen
portlane busy --port 5555 >/dev/null 2>&1
expect "--port: no listener reads free" 1 $?
listen "5555 9101"
OUT=$(portlane busy --port 5555 2>&1); RC=$?
expect "--port: a listener on the port reads busy (positive control)" 0 "$RC"
contains "--port: busy names the listener's pid and argv" "$OUT" "9101 /usr/bin/devsrv --listen 5555"
contains "--port: busy names the port on the holder line" "$OUT" "listening on port 5555"
contains "--port: busy names the listener's cwd" "$OUT" "cwd /w/port-tree"
portlane busy --port 5554 --port 5555 >/dev/null 2>&1
expect "--port is repeatable: the second port is probed" 0 $?
OUT=$(portlane busy --port 5555 --port 05555 2>&1)
contains "--port: a repeated port is named once" "$OUT" "(listening on port 5555)"
portlane busy --port 5554 >/dev/null 2>&1
expect "--port: a listener on another port does not hold this lane" 1 $?
portlane busy --port 5554 --match nothingnamedthis >/dev/null 2>&1
expect "--port with --match: neither holds, free" 1 $?
nx "9001 1 /bin/zsh -l" "9101 1 /usr/bin/devsrv --listen 5555" "9102 1 /usr/bin/lanefake -x"
listen
portlane busy --port 5555 --match lanefake >/dev/null 2>&1
expect "--port with --match: the matched process alone holds the lane" 0 $?
listen "5555 9101"
portlane busy --port 5555 --match nothingnamedthis >/dev/null 2>&1
expect "--port with --match: the listener alone holds the lane" 0 $?
nx "9001 1 /bin/zsh -l" "9101 1 /usr/bin/devsrv --listen 5555"
# excludes read a listener's argv too
for ex in "--exclude devsrv" "--exclude-word 5555" "--exclude-regex dev.rv"; do
    # shellcheck disable=SC2086 # the option and its value are two words on purpose
    portlane busy --port 5555 $ex >/dev/null 2>&1
    expect "--port: $ex hides the listener" 1 $?
done
OUT=$(portlane busy --port 5555 --exclude other 2>&1)
contains "--port: an exclude that does not match leaves the listener" "$OUT" "9101 "
# a listener that is the caller or an ancestor of it is never a holder (real ps: the fake lsof names the fake shell)
ln -s "$(command -v sh)" "$FAKES/laneanc"
mkdir -p "$TMP/ancbin"
cat > "$TMP/ancbin/lsof" <<ANCEOF
#!/bin/sh
case "\$*" in *-iTCP:*) echo "p\$LISTENER_PID"; exit 0 ;; esac
exit 1
ANCEOF
chmod +x "$TMP/ancbin/lsof"
LISTENER_PID=$$ PATH="$TMP/ancbin:$PATH" sh "$LANE" busy --port 5555 >/dev/null 2>&1
expect "--port: a listener that is the caller's own shell chain (this suite) is skipped" 1 $?
"$FAKES/laneanc" -c 'LISTENER_PID=$$ PATH="'"$TMP"'/ancbin:$PATH" sh "'"$LANE"'" busy --port 5555' >/dev/null 2>&1
expect "--port: a listener that is the parent shell is skipped" 1 $?
start_fake lanefake 30
LISTENER_PID=$LAST PATH="$TMP/ancbin:$PATH" sh "$LANE" busy --port 5555 >/dev/null 2>&1
expect "control: a listener that is not an ancestor is busy" 0 $?
stop_fake "$LAST"
# fail closed: a probe that fails reads busy, with one note
listen "5555 9101"
: > "$TMP/lsof-fail"
OUT=$(portlane busy --port 5556 2>&1); RC=$?
expect "--port: a failing lsof reads busy" 0 "$RC"
contains "--port: a failing lsof says so" "$OUT" "port check failed"
OUT=$(portlane wait --port 5556 --timeout 1 2>&1); RC=$?
expect "--port: a failing lsof: wait does not read free" 124 "$RC"
expect "--port: a failing lsof: wait says so once" 1 "$(printf '%s\n' "$OUT" | grep -c 'port check failed')"
OUT=$(portlane run lane-port-f --port 5556 --timeout 1 -- echo STARTED 2>&1); RC=$?
expect "--port: a failing lsof: run does not start" 124 "$RC"
lacks "--port: a failing lsof: the command did not run" "$OUT" "STARTED"
rm -f "$TMP/lsof-fail"
# lsof exits 1 for "nothing listens", and also when it could not look (warnings on stderr, no output): that is a failure
: > "$TMP/lsof-warn"
OUT=$(portlane busy --port 5556 2>&1); RC=$?
expect "--port: an lsof that exits 1 with a warning and no output reads busy" 0 "$RC"
contains "--port: that failure says so" "$OUT" "port check failed"
rm -f "$TMP/lsof-warn"
portlane busy --port 5556 >/dev/null 2>&1
expect "control: exit 1 with no warning is a free port" 1 $?
mkdir -p "$TMP/nolsof"
# every tool but ps is a link to the real one; ps is the fake table wrapper, copied (never through a link: a copy over a
# link to the real ps would write to it)
for t in sh awk sed od tr date sleep ls mkdir mv rm rmdir kill cat id head readlink true grep chmod; do
    p=$(command -v "$t") && [ -x "$p" ] && ln -sf "$p" "$TMP/nolsof/$t"
done
cp "$TMP/psbin/ps" "$TMP/nolsof/ps"
OUT=$(PATH="$TMP/nolsof" "$TMP/nolsof/sh" "$LANE" busy --port 5556 2>&1); RC=$?
expect "--port: no lsof reads busy" 0 "$RC"
contains "--port: no lsof says so" "$OUT" "port check failed"
OUT=$(PATH="$TMP/nolsof" "$TMP/nolsof/sh" "$LANE" busy --match lanefake 2>&1); RC=$?
expect "control: without --port a missing lsof changes nothing" 1 "$RC"
# wait and run on a held port
listen "5555 9101"
portlane wait --port 5555 --timeout 1 >/dev/null 2>&1
expect "--port: wait times out on a held port" 124 $?
OUT=$(portlane wait --port 5555 --timeout 1 2>&1)
contains "--port: wait names the listener" "$OUT" "9101 /usr/bin/devsrv"
( sleep 1; : > "$TMP/lsof-ports" ) &
T0=$(date +%s)
portlane wait --port 5555 --timeout 20 >/dev/null 2>&1
RC=$?
T1=$(date +%s)
expect "--port: wait returns once the listener goes" 0 "$RC"
CASES=$((CASES + 1)); [ $((T1 - T0)) -ge 1 ] || fail "--port: wait returned while the port was held"
listen "5555 9101"
OUT=$(portlane run lane-port --port 5555 --timeout 1 -- echo STARTED 2>&1); RC=$?
expect "--port: run does not start while the port is held" 124 "$RC"
lacks "--port: run's command did not run" "$OUT" "STARTED"
( sleep 1; : > "$TMP/lsof-ports" ) &
OUT=$(portlane run lane-port --port 5555 --timeout 20 -- echo STARTED 2>&1); RC=$?
expect "--port: run starts once the listener goes" 0 "$RC"
contains "--port: run ran its command" "$OUT" "STARTED"
# --slots: a listener is one job, unless it is also a matched process
nx "9001 1 /bin/zsh -l" "9101 1 /usr/bin/devsrv --listen 5555" "9102 1 /usr/bin/lanefake -x"
listen "5555 9101"
OUT=$(portlane busy --port 5555 --match lanefake --slots 2 2>&1); RC=$?
expect "--port --slots 2: a matched process and a listener are two jobs" 0 "$RC"
contains "--port --slots 2: the count" "$OUT" "slots: 2 of 2 in use"
listen "5555 9102"
OUT=$(portlane busy --port 5555 --match lanefake --slots 2 2>&1); RC=$?
expect "--port --slots 2: a listener that is the matched process is one job" 1 "$RC"
contains "--port --slots 2: no double count" "$OUT" "slots: 1 of 2 in use"
# a listener whose ancestor is a matched process is that job, not a new one (a launcher and the child it starts)
nx "9001 1 /bin/zsh -l" "9102 1 /usr/bin/lanefake serve" "9103 9102 /usr/bin/devsrv --listen 5555" "9104 1 /usr/bin/devsrv --listen 5556"
listen "5555 9103"
OUT=$(portlane busy --port 5555 --match lanefake --slots 2 2>&1); RC=$?
expect "--port --slots 2: a listener child of a matched launcher is one job with it" 1 "$RC"
contains "--port --slots 2: the child is one job with its launcher" "$OUT" "slots: 1 of 2 in use"
listen "5555 9103" "5556 9104"
OUT=$(portlane busy --port 5555 --port 5556 --match lanefake --slots 2 2>&1); RC=$?
expect "--port --slots 2: an unrelated listener is a second job" 0 "$RC"
contains "--port --slots 2: the count with an unrelated listener" "$OUT" "slots: 2 of 2 in use"
# a listener whose ancestor is another listener is the same job
nx "9001 1 /bin/zsh -l" "9105 1 /usr/bin/devsrv --master" "9106 9105 /usr/bin/devsrv --worker"
listen "5555 9105" "5555 9106"
OUT=$(portlane busy --port 5555 --slots 2 2>&1); RC=$?
expect "--port --slots 2: a worker listening beside its listening master is one job" 1 "$RC"
contains "--port --slots 2: master and worker are one job" "$OUT" "slots: 1 of 2 in use"
nx "9001 1 /bin/zsh -l" "9101 1 /usr/bin/devsrv --listen 5555"
listen "5555 9101"
portlane busy --port 5555 --slots 2 >/dev/null 2>&1
expect "--port --slots 2: a port-only lane with one listener has a free slot" 1 $?
# usage errors
for bad in 0 70000 65536 x -1 "" 5555x; do
    portlane busy --port "$bad" >/dev/null 2>&1
    expect "--port '$bad' is a usage error" 2 $?
done
portlane busy --port >/dev/null 2>&1
expect "--port needs a value" 2 $?
portlane busy --port 65535 >/dev/null 2>&1
expect "--port 65535 is accepted" 1 $?
portlane busy --port 1 >/dev/null 2>&1
expect "--port 1 is accepted" 1 $?
portlane busy --port 00080 >/dev/null 2>&1
expect "--port 00080 reads as 80" 1 $?
HELP=$(sh "$LANE" --help 2>&1 | tr '\n' ' ' | tr -s ' ')
contains "orch-lane help: --port" "$HELP" "--port <n>"
contains "orch-lane help: --port needs lsof" "$HELP" "needs lsof"
rm -f "$TMP/lsof-ports"
# a live listener (macOS, or Linux with lsof and python3): started and stopped by its own pid
if command -v lsof >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
    LP=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
    mkdir -p "$TMP/livecwd"
    ( cd "$TMP/livecwd" && exec python3 -m http.server "$LP" --bind 127.0.0.1 ) >/dev/null 2>&1 &
    LIVE=$!
    PIDS="$PIDS $LIVE"
    n=0; while [ "$n" -lt 100 ] && ! lsof -nP -iTCP:"$LP" -sTCP:LISTEN >/dev/null 2>&1; do sleep 0.1; n=$((n + 1)); done
    if lsof -nP -iTCP:"$LP" -sTCP:LISTEN >/dev/null 2>&1; then
        OUT=$(sh "$LANE" busy --port "$LP" 2>&1); RC=$?
        expect "--port live: a real listener reads busy" 0 "$RC"
        contains "--port live: names the listener's pid" "$OUT" "$LIVE "
        contains "--port live: names the port" "$OUT" "port $LP"
        kill "$LIVE" 2>/dev/null; wait "$LIVE" 2>/dev/null
        sleep 0.3
        sh "$LANE" busy --port "$LP" >/dev/null 2>&1
        expect "--port live: free once the listener is gone" 1 $?
    else
        # a runner where lsof cannot see this user's own listener (or the server never came up) cannot test the lane
        kill "$LIVE" 2>/dev/null; wait "$LIVE" 2>/dev/null
        echo "NOTE: --port live listener not run: lsof does not see a listener on port $LP within 10s on this machine"
    fi
else
    # a note, not a skip: CI pins the skip count per runner
    echo "NOTE: --port live listener not run: needs lsof and python3"
fi

# --- --filter <name>: a named judge from the core's own table decides which --match processes count -----------------
# `nx` runs `orch-nx-lane filter` found on PATH; a stub there answers as STUB_FILTER says and keeps what it was given.
mkdir -p "$TMP/stubjudge"
cat > "$TMP/stubjudge/orch-nx-lane" <<STUBEOF
#!/bin/sh
[ "\$1" = filter ] || exit 2
cat > "$TMP/judge-in"
case \${STUB_FILTER:-} in
    keep9001) echo "9001 holds: target build" ;;
    exit3) echo "stub judge broke" >&2; exit 3 ;;
    stranger) echo "4242" ;;
    all) awk '{ print \$1 }' "$TMP/judge-in" ;;
esac
exit 0
STUBEOF
chmod +x "$TMP/stubjudge/orch-nx-lane"
judged() { ORCH_LANE_TEST_PROC="$TMP/proc" PATH="$TMP/stubjudge:$TMP/psbin:$PATH" sh "$LANE" "$@"; }
listen
nx "9001 1 /usr/local/bin/node /w/a.js" "9002 1 /usr/local/bin/node /w/b.js"
OUT=$(judged busy --match node 2>&1); RC=$?
expect "--filter control: with no judge both node processes hold" 0 "$RC"
contains "--filter control: 9002 is listed with no judge" "$OUT" "9002 "
OUT=$(STUB_FILTER=keep9001 judged busy --match node --filter nx 2>&1); RC=$?
expect "--filter: a pid the judge prints holds" 0 "$RC"
contains "--filter: the kept pid is listed" "$OUT" "9001 "
contains "--filter: its note follows the argv" "$OUT" "/w/a.js  (holds: target build)"
lacks "--filter: a pid the judge does not print is not listed" "$OUT" "9002 "
contains "--filter: the judge reads <pid> <argv> lines" "$(cat "$TMP/judge-in")" "9002 /usr/local/bin/node /w/b.js"
STUB_FILTER=none judged busy --match node --filter nx >/dev/null 2>&1
expect "--filter: nothing printed reads free" 1 $?
OUT=$(STUB_FILTER=exit3 judged busy --match node --filter nx 2>&1); RC=$?
expect "--filter: a judge that exits above 1 reads busy (fail closed)" 0 "$RC"
contains "--filter: the failed check is named" "$OUT" "the --filter check failed"
OUT=$(STUB_FILTER=stranger judged busy --match node --filter nx 2>&1); RC=$?
expect "--filter: a printed pid it was not given reads busy" 0 "$RC"
contains "--filter: the stranger pid is a failed check" "$OUT" "the --filter check failed"
STUB_FILTER=exit3 judged wait --match node --filter nx --timeout 1 >/dev/null 2>&1
expect "--filter: wait on a failing judge times out, never reads free" 124 $?
STUB_FILTER=all judged busy --match node --filter nx --filter nx >/dev/null 2>&1
expect "--filter: the same name twice is accepted" 0 $?
OUT=$(STUB_FILTER=keep9001 judged busy --match node --filter nx --slots 2 2>&1); RC=$?
expect "--filter with --slots: only the kept process is a job" 1 "$RC"
contains "--filter with --slots: the count is of the kept set" "$OUT" "slots: 1 of 2 in use"
STUB_FILTER=all judged busy --match node --filter nx --slots 2 >/dev/null 2>&1
expect "--filter with --slots control: both kept are two jobs" 0 $?
nx "9001 1 /usr/local/bin/node /w/a.js" "9101 1 /usr/bin/devsrv --listen 5555"
listen "5555 9101"
STUB_FILTER=none judged busy --match node --filter nx --port 5555 >/dev/null 2>&1
expect "--filter: a --port listener is not passed to the judge" 0 $?
lacks "--filter: the judge was not given the listener" "$(cat "$TMP/judge-in")" "9101"
listen
one_line_usage_core() { # a usage error: exit 2, one stderr line
    judged "$@" >"$TMP/uo" 2>"$TMP/ue"; RC=$?
    expect "--filter $2: exit 2" 2 "$RC"
    CASES=$((CASES + 1)); [ "$(wc -l < "$TMP/ue" | tr -d ' ')" = 1 ] || fail "--filter $2: stderr is not one line"
}
# planted violations of the closed table: a caller's string is never run
rm -f "$TMP/judge-in"
one_line_usage_core busy --filter evil --match node
one_line_usage_core busy --filter 'sh -c x' --match node
one_line_usage_core busy --filter "$TMP/stubjudge/orch-nx-lane" --match node
CASES=$((CASES + 1)); [ ! -e "$TMP/judge-in" ] || fail "--filter: a refused name still ran a judge"
judged busy --filter nx >/dev/null 2>&1
expect "--filter needs --match" 2 $?
contains "orch-lane help names --filter <name>" "$(sh "$LANE" --help 2>&1)" "--filter <name>"
# the real judge reads an argv that is not UTF-8 (a path byte): judged, not a failed check
printf '9001 1 /usr/local/bin/node /w/node_modules/.bin/nx build caf\377\n' > "$TMP/ps-table"
: > "$TMP/ps-comm"
OUT=$(nxlane busy 2>&1); RC=$?
expect "--filter nx: a non-UTF-8 argv is judged" 0 "$RC"
contains "--filter nx: it holds by its target" "$OUT" "target build"
lacks "--filter nx: it is not a failed check" "$OUT" "check failed"
printf '9001 1 /usr/local/bin/node /w/node_modules/.bin/nx serve caf\377\n' > "$TMP/ps-table"
nxlane busy >/dev/null 2>&1
expect "--filter nx: a non-UTF-8 dev server reads free" 1 $?

# --- the nx lane on a real node process (skipped without node) ---------------------------------------------------
if command -v node >/dev/null 2>&1; then
    LIVEWS="$TMP/livews"
    mkdir -p "$LIVEWS/node_modules/nx/bin" "$LIVEWS/node_modules/nx/src/daemon/server"
    printf 'setTimeout(function () {}, 30000);\n' > "$LIVEWS/node_modules/nx/bin/nx.js"
    cp "$LIVEWS/node_modules/nx/bin/nx.js" "$LIVEWS/node_modules/nx/src/daemon/server/start.js"
    LIVEWS=$(cd "$LIVEWS" && pwd -P)
    ( cd "$LIVEWS" && exec node "$LIVEWS/node_modules/nx/bin/nx.js" build app ) >/dev/null 2>&1 &
    NXPID=$!
    ( cd "$LIVEWS" && exec node "$LIVEWS/node_modules/nx/src/daemon/server/start.js" ) >/dev/null 2>&1 &
    DPID=$!
    PIDS="$PIDS $NXPID $DPID"
    sleep 0.6
    OUT=$(sh "$NXLANE" busy 2>&1)
    contains "live: a node process running nx/bin/nx.js is listed by its pid" "$OUT" "$NXPID "
    contains "live: it is named with its worktree" "$OUT" "cwd $LIVEWS"
    lacks "live: a node process running the daemon's start.js is not listed" "$OUT" "$DPID "
    kill "$NXPID" "$DPID" 2>/dev/null; wait "$NXPID" "$DPID" 2>/dev/null
    # a server target's hidden build: `nx preview web` reads free, and holds while a child runs a listed Nx task (Nx
    # sets NX_TASK_TARGET_TARGET on each task process); once that child exits, only the server runs and the lane is free
    mkdir -p "$LIVEWS/node_modules/.bin"
    # The child task writes its pid to the marker (argv[4]) once it runs, so its environment is set by then; the test
    # waits on that marker and on the child's exit, never on a fixed sleep.
    cat > "$LIVEWS/node_modules/.bin/nx" <<'JSEOF'
var spawn = require("child_process").spawn;
var env = Object.assign({}, process.env, {NX_TASK_TARGET_PROJECT: "web", NX_TASK_TARGET_TARGET: process.argv[3]});
var task = "require('fs').writeFileSync(process.argv[1], String(process.pid)); setTimeout(function () {}, 30000)";
spawn(process.execPath, ["-e", task, process.argv[4]], {env: env, stdio: "ignore"});
setTimeout(function () {}, 30000);
JSEOF
    # live_task <target> <marker>: start `nx preview <target>` whose child runs task <target>; sets PVPID and CPID once
    # the child has written the marker (CPID empty if it never does within 10 s)
    live_task() {
        rm -f "$2"
        ( cd "$LIVEWS" && exec node "$LIVEWS/node_modules/.bin/nx" preview "$1" "$2" ) >/dev/null 2>&1 &
        PVPID=$!
        PIDS="$PIDS $PVPID"
        n=0; while [ "$n" -lt 100 ] && [ ! -s "$2" ]; do sleep 0.1; n=$((n + 1)); done
        CPID=$(cat "$2" 2>/dev/null)
        PIDS="$PIDS $CPID"
    }
    live_task build "$LIVEWS/task1.pid"
    expect "live: the task child started within 10 s" yes "$([ -n "$CPID" ] && echo yes || echo no)"
    OUT=$(sh "$NXLANE" busy 2>&1)
    contains "live: a free-reading run holds while its child runs a listed task" "$OUT" "$PVPID "
    contains "live: the note names the listed task, in fixed text" "$OUT" "running a listed task: build (pid $CPID)"
    [ -z "$CPID" ] || kill "$CPID" 2>/dev/null
    n=0; while [ "$n" -lt 100 ] && [ -n "$CPID" ] && kill -0 "$CPID" 2>/dev/null; do sleep 0.1; n=$((n + 1)); done
    OUT=$(sh "$NXLANE" busy 2>&1)
    lacks "live: once the task child exits, the server alone is free" "$OUT" "$PVPID "
    kill "$PVPID" 2>/dev/null; wait "$PVPID" 2>/dev/null
    live_task preview "$LIVEWS/task2.pid"
    expect "live control: the off-list task child started within 10 s" yes "$([ -n "$CPID" ] && echo yes || echo no)"
    lacks "live control: a child running an off-list task does not hold" "$(sh "$NXLANE" busy 2>&1)" "$PVPID "
    [ -z "$CPID" ] || kill "$CPID" 2>/dev/null
    kill "$PVPID" 2>/dev/null; wait "$PVPID" 2>/dev/null
else
    skip "the nx lane on a real node process: no node on this machine"
fi

# --- wait: a waiter chained before its command does not wait on itself -------------------------------------------
start_fake lanefake 2
T0=$(date +%s)
sh "$LANE" wait --match lanefake --timeout 20 >/dev/null 2>&1
RC=$?
T1=$(date +%s)
expect "wait returns once the holder exits" 0 "$RC"
CASES=$((CASES + 1))
[ $((T1 - T0)) -ge 1 ] || fail "wait returned before the holder exited"
CASES=$((CASES + 1))
[ $((T1 - T0)) -le 8 ] || fail "wait took too long: $((T1 - T0))s"
OUT=$(sh -c "sh '$LANE' wait --match lanefake --timeout 20 && echo chained-ran" 2>&1)
contains "a chained waiter runs its command" "$OUT" "chained-ran"
start_fake lanefake 30
sh "$LANE" wait --match lanefake --timeout 1 >/dev/null 2>&1
expect "wait times out with 124" 124 $?
stop_fake "$LAST"

# --- run: lock, wait, run, exit status ---------------------------------------------------------------------------
OUT=$(sh "$LANE" run lane-a -- sh -c 'echo ran-it' 2>&1); RC=$?
expect "run executes the command" 0 "$RC"
contains "run output" "$OUT" "ran-it"
sh "$LANE" run lane-a -- sh -c 'exit 7' >/dev/null 2>&1
expect "run passes the command's exit status through" 7 $?
CASES=$((CASES + 1))
[ -z "$(ls "$ORCH_LANE_DIR" 2>/dev/null)" ] || fail "run left a lock behind: $(ls "$ORCH_LANE_DIR")"
sh "$LANE" run lane-a >/dev/null 2>&1
expect "run needs a command" 2 $?
sh "$LANE" run -- sh -c true >/dev/null 2>&1
expect "run needs a lane name" 2 $?
sh "$LANE" frobnicate >/dev/null 2>&1
expect "unknown subcommand" 2 $?

# run waits for a matching process before starting
start_fake lanefake 2
T0=$(date +%s)
sh "$LANE" run lane-b --match lanefake --timeout 20 -- sh -c 'echo after-holder' >/dev/null 2>&1
RC=$?
T1=$(date +%s)
expect "run waits for the matching holder" 0 "$RC"
CASES=$((CASES + 1))
[ $((T1 - T0)) -ge 1 ] || fail "run did not wait for the holder"

# --- test_two_runs_serialise -------------------------------------------------------------------------------------
LOG="$TMP/serial.log"
: > "$LOG"
job() { sh "$LANE" run serial -- sh -c "echo start \$(date +%s) >> '$LOG'; sleep 2; echo end \$(date +%s) >> '$LOG'"; }
job &
A=$!
sleep 0.3
job &
B=$!
wait $A $B
CASES=$((CASES + 1))
if [ "$(wc -l < "$LOG" | tr -d ' ')" != 4 ]; then
    fail "two runs: expected 4 log lines, got: $(cat "$LOG")"
else
    # lines must alternate start/end: start end start end, and the second start is not before the first end
    # shellcheck disable=SC2046 # the words are split on purpose, one start:end pair each
    set -- $(awk '{print $1":"$2}' "$LOG")
    case "$1 $2 $3 $4" in
        start:*" end:"*" start:"*" end:"*) ;;
        *) fail "two runs overlapped: $(cat "$LOG")" ;;
    esac
    E1=${2#end:}
    S2=${3#start:}
    CASES=$((CASES + 1))
    [ "$S2" -ge "$E1" ] || fail "second run started ($S2) before the first ended ($E1)"
fi

# --- stale lock from a dead pid is recovered ---------------------------------------------------------------------
sh -c 'echo $$' > "$TMP/deadpid"
DEAD=$(cat "$TMP/deadpid")
mkdir -p "$ORCH_LANE_DIR/stale.lock"
echo "$DEAD" > "$ORCH_LANE_DIR/stale.lock/pid"
OUT=$(sh "$LANE" run stale --timeout 10 -- sh -c 'echo recovered' 2>&1); RC=$?
expect "a stale lock is recovered" 0 "$RC"
contains "stale recovery runs the command" "$OUT" "recovered"

# a live holder keeps the lock: the second run times out with 124
mkdir -p "$ORCH_LANE_DIR/held.lock"
sh -c 'sleep 30; :' orch-lane-holder &
HOLDER=$!
PIDS="$PIDS $HOLDER"
echo "$HOLDER" > "$ORCH_LANE_DIR/held.lock/pid"
sh "$LANE" run held --timeout 1 -- sh -c 'echo should-not-run' >"$TMP/held.out" 2>&1
expect "a live lock holder blocks the run" 124 $?
lacks "blocked run did not run" "$(cat "$TMP/held.out")" "should-not-run"

# a run started as orc-lane (the alias link) holds the lane: the liveness probe must accept that name, or a second run
# would take the lock as a dead run's and run beside it
mkdir -p "$TMP/alias-bin"
ln -s "$LANE" "$TMP/alias-bin/orc-lane"
sh "$TMP/alias-bin/orc-lane" run viaalias --timeout 20 -- sleep 6 >/dev/null 2>&1 &
AL=$!
PIDS="$PIDS $AL"
sleep 1.5
sh "$LANE" run viaalias --timeout 1 -- sh -c 'echo should-not-run' >"$TMP/alias.out" 2>&1
expect "a run held through orc-lane blocks a second run" 124 $?
lacks "the second run did not run beside the alias run" "$(cat "$TMP/alias.out")" "should-not-run"
kill "$AL" 2>/dev/null
wait "$AL" 2>/dev/null
sleep 1

# a killed run releases its lock
sh "$LANE" run killed -- sleep 37 >/dev/null 2>&1 &
K=$!
sleep 1
kill "$K" 2>/dev/null
wait "$K" 2>/dev/null
sleep 1
CASES=$((CASES + 1))
if ps -A -o args= | grep -q "^sleep 37$"; then fail "a killed run left its command running"; pkill -x -f "sleep 37" 2>/dev/null; fi
OUT=$(sh "$LANE" run killed --timeout 5 -- sh -c 'echo reacquired' 2>&1); RC=$?
expect "a killed run's lock is recoverable" 0 "$RC"

# an interrupt reaches the command and frees the lane (a background job ignores SIGINT, so it is passed on)
sh "$LANE" run intr -- sleep 38 >/dev/null 2>&1 &
K=$!
sleep 1
kill -INT "$K" 2>/dev/null
wait "$K" 2>/dev/null
sleep 1
CASES=$((CASES + 1))
if ps -A -o args= | grep -q "^sleep 38$"; then fail "SIGINT left the command running"; pkill -x -f "sleep 38" 2>/dev/null; fi
OUT=$(sh "$LANE" run intr --timeout 5 -- sh -c 'echo free-after-int' 2>&1); RC=$?
expect "the lane is free after SIGINT" 0 "$RC"

# a command run under the lane may call the same lane (a git hook through orch-nx-lane): no deadlock
OUT=$(sh "$LANE" run nest --timeout 8 -- sh "$LANE" run nest --timeout 8 -- sh -c 'echo inner-ran' 2>&1); RC=$?
expect "a nested run on the same lane does not deadlock" 0 "$RC"
contains "nested run output" "$OUT" "inner-ran"
CASES=$((CASES + 1))
[ -z "$(ls "$ORCH_LANE_DIR/nest.lock" 2>/dev/null)" ] || fail "nested run left its lock"

# stale-lock recovery under contention: six runs race for a lane left behind by a dead pid; no two overlap
mkdir -p "$ORCH_LANE_DIR/race.lock"
echo "$DEAD" > "$ORCH_LANE_DIR/race.lock/pid"
RLOG="$TMP/race.log"
: > "$RLOG"
rjob() { sh "$LANE" run race --timeout 60 -- sh -c "echo s >> '$RLOG'; sleep 1; echo e >> '$RLOG'"; }
for _i in 1 2 3 4 5 6; do rjob & done
wait
CASES=$((CASES + 1))
if [ "$(tr -d '\n' < "$RLOG")" != "sesesesesese" ]; then fail "racing recoveries overlapped or lost a run: $(tr '\n' ' ' < "$RLOG")"; fi
CASES=$((CASES + 1))
# shellcheck disable=SC2010 # the names are plain and ls -A includes the dotfiles a glob would miss
[ -z "$(ls -A "$ORCH_LANE_DIR" | grep -E 'race|recover')" ] || fail "race left lock directories: $(ls -A "$ORCH_LANE_DIR")"

# --- an ignore pattern (the wait hook's nx_wait_ignore) passed as --exclude-regex: an ignored holder is not counted ----
IGN='nx([.]js)? run tools:check( |$)'
nx "9001 1 /usr/local/bin/node /w/node_modules/.bin/nx run tools:check" "9002 9001 /usr/local/bin/node /w/node_modules/nx/bin/nx.js run tools:check"
nxlane busy >/dev/null 2>&1
expect "ignore: check is off the default list, so the run is free with no pattern" 1 $?
# `check` (and `checkall`) listed: the runs hold, so a free read below is the pattern's doing
export ORCH_NX_LANE_TARGETS="check checkall"
nxlane busy >/dev/null 2>&1
expect "ignore: an uncached check run alone holds the lane without the pattern (control)" 0 $?
nxlane busy --exclude-regex "$IGN" >/dev/null 2>&1
expect "ignore: --exclude-regex drops an ignored holder, launcher and child" 1 $?
nxlane busy --exclude-regex 'nx run tools:check( |$)' >/dev/null 2>&1
expect "ignore: a pattern that says 'nx run' misses the nx.js child, which still holds the lane (why the docs say nx([.]js)?)" 0 $?
nxlane wait --timeout 1 --exclude-regex "$IGN" >/dev/null 2>&1
expect "ignore: wait does not wait on an ignored holder" 0 $?
nx "9001 1 /usr/local/bin/node /w/node_modules/.bin/nx run tools:check" "9003 1 /usr/local/bin/node /w/node_modules/.bin/nx build app"
OUT=$(nxlane wait --timeout 1 --exclude-regex "$IGN" 2>&1); RC=$?
expect "ignore: a heavy holder next to an ignored one still holds the lane" 124 "$RC"
contains "ignore: the heavy holder is named" "$OUT" "nx build app"
lacks "ignore: the ignored holder is not named" "$OUT" "tools:check"
nx "9004 1 /usr/local/bin/node /w/node_modules/.bin/nx run tools:checkall"
nxlane busy --exclude-regex "$IGN" >/dev/null 2>&1
expect "ignore: a longer target name is not ignored by a pattern that ends the word" 0 $?
unset ORCH_NX_LANE_TARGETS

# --- orch-nx-lane run uses one lane for the machine ---------------------------------------------------------------
nx "9001 1 /bin/zsh -l"
OUT=$(nxlane run -- sh -c 'echo nx-ran' 2>&1); RC=$?
expect "orch-nx-lane run" 0 "$RC"
contains "orch-nx-lane run output" "$OUT" "nx-ran"
nxlane wait --timeout 5 >/dev/null 2>&1
expect "orch-nx-lane wait when free" 0 $?
nxlane >/dev/null 2>&1
expect "orch-nx-lane needs a subcommand" 2 $?
nx "9001 1 /usr/local/bin/node /w/node_modules/.bin/nx build app"
nxlane run --timeout 1 -- sh -c 'echo should-not-run' >"$TMP/nx.out" 2>&1
expect "orch-nx-lane run waits for a busy lane" 124 $?
lacks "busy nx lane did not run" "$(cat "$TMP/nx.out")" "should-not-run"
# run skips the lock only when the command IS one Nx invocation that reads free; the lane is busy here, so a command that
# takes the lock times out (124) and one that skips it runs at once
mkdir -p "$TMP/fakenx"
printf '#!/bin/sh\necho "fake-nx-ran $*"\n' > "$TMP/fakenx/nx"
chmod +x "$TMP/fakenx/nx"
fnx() { ORCH_LANE_TEST_PROC="$TMP/proc" PATH="$TMP/fakenx:$TMP/psbin:$PATH" sh "$NXLANE" "$@"; }
for cmd in "nx serve web" "nx preview web" "nx --verbose dev web" "nx run web:serve:development"; do
    # shellcheck disable=SC2086 # the command's words are split on purpose
    OUT=$(fnx run --timeout 1 -- $cmd 2>&1); RC=$?
    expect "run without the lock: $cmd" 0 "$RC"
    contains "run without the lock: $cmd ran" "$OUT" "fake-nx-ran"
    contains "run without the lock: $cmd says so" "$OUT" "without the lane"
done
for cmd in "nx build web" "nx affected" "nx run-many -t serve,lint" "nx exec -- tsc" "echo nx serve web" \
    "sh -c nx_serve_web" "nx serve web;x" "nx serve \$P"; do
    # shellcheck disable=SC2086 # the command's words are split on purpose
    OUT=$(fnx run --timeout 1 -- $cmd 2>&1); RC=$?
    expect "run takes the lock: $cmd" 124 "$RC"
    lacks "run takes the lock: $cmd did not run" "$OUT" "fake-nx-ran"
done
# a script that names nx in its arguments is not one Nx invocation, so it takes the lock
OUT=$(fnx run --timeout 1 -- sh -c 'nx serve web' 2>&1); RC=$?
expect "run takes the lock: a shell running nx" 124 "$RC"
# called by a relative path from another folder, it still finds its own judge (its bin/ is made absolute)
OUT=$(cd "$HERE/../../orchestrator-nx" && ORCH_LANE_TEST_PROC="$TMP/proc" PATH="$TMP/psbin:$PATH" sh ./bin/orch-nx-lane busy 2>&1); RC=$?
expect "a relative path: the lane is busy with the build" 0 "$RC"
contains "a relative path: the holder is judged" "$OUT" "holds: target build"

# --- headline probe: timeout and poll handling ---------------------------------------------------------------------
# bounded <secs> <cmd...>: run cmd; kill it and return 99 if it is still running after <secs> (so a hang fails a test, not the suite)
bounded() {
    limit=$1; shift
    "$@" >"$TMP/bounded.out" 2>&1 &
    bp=$!
    t0=$(date +%s)
    while kill -0 "$bp" 2>/dev/null; do
        if [ $(( $(date +%s) - t0 )) -ge "$limit" ]; then kill "$bp" 2>/dev/null; wait "$bp" 2>/dev/null; return 99; fi
        sleep 0.2
    done
    wait "$bp"
    return $?
}
start_fake tmofake 150
for bad in abc 1.5 5s "" 99999999999999999999 -3; do
    bounded 10 sh "$LANE" run tmo --match tmofake --timeout "$bad" -- echo STARTED
    expect "run --timeout '$bad' is a usage error" 2 "$?"
    lacks "run --timeout '$bad' did not start the command" "$(cat "$TMP/bounded.out")" "STARTED"
    bounded 10 sh "$LANE" wait tmo --match tmofake --timeout "$bad"
    expect "wait --timeout '$bad' is a usage error" 2 "$?"
done
for badpoll in abc 0 1.2.3; do
    bounded 10 env ORCH_LANE_POLL=$badpoll sh "$LANE" wait --match tmofake --timeout 1
    expect "ORCH_LANE_POLL='$badpoll' is a usage error" 2 "$?"
done
# the deadline holds even with a long poll: --timeout 1 with a 5 s poll returns in about a second, not five
T0=$(date +%s)
bounded 20 env ORCH_LANE_POLL=5 sh "$LANE" wait --match tmofake --timeout 1
RC=$?
ELAPSED=$(( $(date +%s) - T0 ))
expect "wait --timeout 1 with a long poll times out" 124 "$RC"
CASES=$((CASES + 1))
[ "$ELAPSED" -le 3 ] || fail "the deadline overshot by the poll interval: ${ELAPSED}s for --timeout 1"
stop_fake "$LAST"
# A leftover recovery mutex (an older orch-lane's `.recover` directory) is ignored: recovery needs no mutex, so the
# dead holder's lock is recovered and the run starts within --timeout.
mkdir -p "$ORCH_LANE_DIR/orph.lock"
echo "$DEAD" > "$ORCH_LANE_DIR/orph.lock/pid"
mkdir "$ORCH_LANE_DIR/orph.recover"
T0=$(date +%s)
bounded 20 sh "$LANE" run orph --match nothing-matches --timeout 2 -- echo STARTED
RC=$?
ELAPSED=$(( $(date +%s) - T0 ))
expect "a leftover recovery mutex does not block recovery" 0 "$RC"
contains "a leftover recovery mutex: the run started" "$(cat "$TMP/bounded.out")" "STARTED"
CASES=$((CASES + 1))
[ "$ELAPSED" -le 6 ] || fail "run took ${ELAPSED}s behind a leftover recovery mutex"
rmdir "$ORCH_LANE_DIR/orph.recover" 2>/dev/null; rm -rf "$ORCH_LANE_DIR/orph.lock"

# a timeout with leading zeros is decimal seconds, never octal (08 is not an arithmetic error, 010 is not 8 s)
for zt in 08 09 00 010; do
    bounded 10 sh "$LANE" run zt --match nothing-matches --timeout "$zt" -- echo STARTED
    expect "run --timeout '$zt' runs the command" 0 "$?"
    contains "run --timeout '$zt' started the command" "$(cat "$TMP/bounded.out")" "STARTED"
done
# --timeout 0 still takes a lock its dead holder left: recovery frees it, so there is nothing to wait for
mkdir -p "$ORCH_LANE_DIR/zero.lock"
echo "$DEAD" > "$ORCH_LANE_DIR/zero.lock/pid"
bounded 10 sh "$LANE" run zero --timeout 0 -- echo STARTED
expect "run --timeout 0 recovers a dead holder's lock and runs" 0 "$?"
contains "run --timeout 0 after recovery started the command" "$(cat "$TMP/bounded.out")" "STARTED"

# A lock that cannot be created is never retried without a deadline: run returns 124 by --timeout, not a spin.
# A regular file where the lock dir goes makes mkdir fail for every user, root included.
: > "$ORCH_LANE_DIR/blocked.lock"
for bt in 2 0; do
    T0=$(date +%s)
    bounded 10 sh "$LANE" run blocked --timeout "$bt" -- echo STARTED
    RC=$?
    ELAPSED=$(( $(date +%s) - T0 ))
    expect "run --timeout $bt over an uncreatable lock (a file in the way) times out" 124 "$RC"
    lacks "run --timeout $bt over an uncreatable lock did not start the command" "$(cat "$TMP/bounded.out")" "STARTED"
    CASES=$((CASES + 1))
    [ "$ELAPSED" -le $((bt + 3)) ] || fail "run --timeout $bt over an uncreatable lock took ${ELAPSED}s"
done
rm -f "$ORCH_LANE_DIR/blocked.lock"
# The same with a lock root this user cannot write. Root ignores the mode bits, so the case is skipped (and counted) there.
if [ "$(id -u)" = 0 ]; then
    skip "uncreatable lock root (mode 555): running as root, which ignores directory permissions"
else
    RO="$TMP/ro-locks"
    mkdir -p "$RO"
    chmod 555 "$RO"
    for bt in 2 0; do
        T0=$(date +%s)
        bounded 10 env ORCH_LANE_DIR=$RO sh "$LANE" run ro --timeout "$bt" -- echo STARTED
        RC=$?
        ELAPSED=$(( $(date +%s) - T0 ))
        expect "run --timeout $bt under a read-only lock root times out" 124 "$RC"
        lacks "run --timeout $bt under a read-only lock root did not start the command" "$(cat "$TMP/bounded.out")" "STARTED"
        CASES=$((CASES + 1))
        [ "$ELAPSED" -le $((bt + 3)) ] || fail "run --timeout $bt under a read-only lock root took ${ELAPSED}s"
    done
    chmod 755 "$RO"
fi

# Leading zeros are stripped before the 9-digit cap: ten zeros is 0 s, and an 11-character 1 is 1 s. Ten real digits
# are still too large.
for zt in 0000000000 00000000001; do
    bounded 10 sh "$LANE" run zt --match nothing-matches --timeout "$zt" -- echo STARTED
    expect "run --timeout '$zt' runs the command" 0 "$?"
    contains "run --timeout '$zt' started the command" "$(cat "$TMP/bounded.out")" "STARTED"
done
bounded 10 sh "$LANE" run zt --match nothing-matches --timeout 1000000000 -- echo STARTED
expect "run --timeout with ten significant digits is a usage error" 2 "$?"

# --- the lock never has two holders, whatever the scheduling ------------------------------------------------------
# Test seams (inert unless ORCH_LANE_TEST_SEAM_DIR is set): at each named point a run touches <dir>/<point>.<pid>, and
# when ORCH_LANE_TEST_SEAMS names the point it waits there until <dir>/<point>.go exists. Points: acquire (the claim is
# built but not yet in place), recover (a dead holder is judged, nothing removed yet), held (about to wait on a live
# holder).
SEAMS="$TMP/seams"
mkdir -p "$SEAMS"
# await <secs> <condition>: poll until the shell condition holds; 1 if it never does
await() {
    lim=$(( $1 * 20 )); shift; n=0
    while ! eval "$*"; do
        n=$((n + 1)); [ "$n" -ge "$lim" ] && return 1
        sleep 0.05
    done
}
# hold_cmd <tag> <log>: a command that logs "<tag>-start", waits (at most 20 s) for $TMP/<tag>.done, logs "<tag>-end"
hold_cmd() {
    echo "echo $1-start >> '$2'; i=0; while [ ! -e '$TMP/$1.done' ] && [ \$i -lt 400 ]; do sleep 0.05; i=\$((i + 1)); done; echo $1-end >> '$2'"
}
# serial <label> <log>: the log never shows two commands running at once
serial() {
    CASES=$((CASES + 1))
    awk '/-start$/ { if (++d > 1) bad = 1 } /-end$/ { d-- } END { exit bad }' "$2" || fail "$1: two holders ran at once: $(tr '\n' ' ' < "$2")"
}
seamrun() { # seamrun <pause points> <lane run args...>: a run in the background with the seams on; sets SP
    pts=$1; shift
    ORCH_LANE_TEST_SEAM_DIR=$SEAMS ORCH_LANE_TEST_SEAMS=$pts sh "$LANE" run "$@" >/dev/null 2>&1 &
    SP=$!
    PIDS="$PIDS $SP"
}

# 1. A holder paused after it has started to claim the lock, before the claim is complete (a stall after mkdir and before the
# pid write). A second run takes the lane meanwhile. When the first resumes, it
# must wait for the second, never run beside it.
LOG1="$TMP/pause.log"; : > "$LOG1"
seamrun acquire pause --timeout 40 -- sh -c "$(hold_cmd H1 "$LOG1")"
H=$SP
await 10 '[ -e "$SEAMS/acquire.$H" ]' || fail "paused holder never reached its pause point"
seamrun "" pause --timeout 40 -- sh -c "$(hold_cmd B1 "$LOG1")"
B=$SP
await 10 'grep -q B1-start "$LOG1"' || fail "the second run never took the lane from a paused claim"
bounded 10 sh "$LANE" run pause --timeout 2 -- sh -c "echo C1-start >> '$LOG1'; echo C1-end >> '$LOG1'"
expect "control: while the second run holds the lane, a third is blocked" 124 "$?"
touch "$SEAMS/acquire.go"
await 10 'grep -q H1-start "$LOG1" || [ -e "$SEAMS/held.$H" ]' || fail "the resumed holder neither ran nor waited"
touch "$TMP/B1.done"
await 10 'grep -q B1-end "$LOG1"'
await 15 'grep -q H1-start "$LOG1"' || fail "the resumed holder never ran after the lane was freed"
touch "$TMP/H1.done"
wait "$H" "$B" 2>/dev/null
serial "a holder paused mid-claim" "$LOG1"
contains "a paused holder runs after the run that took the lane" "$(tr '\n' ' ' < "$LOG1")" "B1-start B1-end H1-start H1-end"
rm -f "$SEAMS"/*

# 2. The late-pid-write repro, kept as written: a claim left without a pid (simulated by mkdir), a run that takes the lane, then
# the stalled claimant's late pid write (simulated: a pid that has since died). The control first: before the late
# write, a third run is blocked.
LOG2="$TMP/late.log"; : > "$LOG2"
mkdir -p "$ORCH_LANE_DIR/late.lock"
sh "$LANE" run late --timeout 40 -- sh -c "$(hold_cmd B2 "$LOG2")" >/dev/null 2>&1 &
B=$!
PIDS="$PIDS $B"
await 10 'grep -q B2-start "$LOG2"' || fail "a run never took a lock left without a pid"
bounded 10 sh "$LANE" run late --timeout 2 -- sh -c "echo C2-start >> '$LOG2'; echo C2-end >> '$LOG2'"
expect "late-write control (no late write): a third run is blocked" 124 "$?"
echo "$DEAD" > "$ORCH_LANE_DIR/late.lock/pid"
bounded 10 sh "$LANE" run late --timeout 2 -- sh -c "echo C2-start >> '$LOG2'; echo C2-end >> '$LOG2'"
expect "late pid write: after the late pid write, a third run is still blocked" 124 "$?"
touch "$TMP/B2.done"
wait "$B" 2>/dev/null
serial "a late pid write" "$LOG2"
bounded 10 sh "$LANE" run late --timeout 5 -- echo STARTED
expect "after the holder leaves, the late write's dead pid does not block the lane" 0 "$?"
CASES=$((CASES + 1))
[ ! -e "$ORCH_LANE_DIR/late.lock" ] || fail "the late-write lane left its lock: $(ls -A "$ORCH_LANE_DIR/late.lock")"

# 3. A recoverer that judged a dead holder's lock and then stalls (stalled for longer than the minute after which its
# recovery mutex is cleared; the test ages the mutex instead of waiting). Another run recovers and takes the lane. The
# stalled recoverer must not remove the live lock when it resumes.
LOG3="$TMP/rr.log"; : > "$LOG3"
mkdir -p "$ORCH_LANE_DIR/rr.lock"
echo "$DEAD" > "$ORCH_LANE_DIR/rr.lock/pid"
seamrun recover rr --timeout 40 -- sh -c "$(hold_cmd R1 "$LOG3")"
R1=$SP
await 10 '[ -e "$SEAMS/recover.$R1" ]' || fail "the first recoverer never reached its pause point"
[ -d "$ORCH_LANE_DIR/rr.recover" ] && touch -t 202001010000 "$ORCH_LANE_DIR/rr.recover"
seamrun "" rr --timeout 40 -- sh -c "$(hold_cmd R2 "$LOG3")"
R2=$SP
await 10 'grep -q R2-start "$LOG3"' || fail "the second recoverer never took the lane"
touch "$SEAMS/recover.go"
await 10 'grep -q R1-start "$LOG3" || [ -e "$SEAMS/held.$R1" ]' || fail "the resumed recoverer neither ran nor waited"
bounded 10 sh "$LANE" run rr --timeout 1 -- sh -c "echo C3-start >> '$LOG3'; echo C3-end >> '$LOG3'"
expect "a stalled recoverer leaves the live lock in place: a third run is blocked" 124 "$?"
touch "$TMP/R2.done"
await 15 'grep -q R1-start "$LOG3"' || fail "the stalled recoverer never ran after the lane was freed"
touch "$TMP/R1.done"
wait "$R1" "$R2" 2>/dev/null
serial "a stalled recoverer" "$LOG3"
rm -f "$SEAMS"/*

# The seams are inert unless their directory is named.
bounded 10 env ORCH_LANE_TEST_SEAMS="acquire recover held" sh "$LANE" run inert --timeout 5 -- echo STARTED
expect "seam names without a seam directory change nothing" 0 "$?"

# A marker that cannot be written (the seam directory is missing) is not fatal: `:` is a special builtin, so a failed
# redirection on it would end the whole script with status 2 under dash.
bounded 10 env ORCH_LANE_TEST_SEAM_DIR="$TMP/no-such-seam-dir" sh "$LANE" run inert --timeout 5 -- echo STARTED
expect "an unwritable seam marker does not end the run" 0 "$?"
contains "an unwritable seam marker: the command still ran" "$(cat "$TMP/bounded.out")" "STARTED"

# No staging directory or lock is left behind by any of the runs above.
CASES=$((CASES + 1))
# shellcheck disable=SC2010 # the names are plain and ls -A includes the dotfiles a glob would miss
LEFT=$(ls -A "$ORCH_LANE_DIR" | grep -E '^\.stage|^(pause|late|rr|inert)\.lock$')
[ -z "$LEFT" ] || fail "runs left lock or staging entries: $LEFT"

# Locks in this version's form: the directory holds owner.<pid>.<nonce>.
mkdir -p "$ORCH_LANE_DIR/fmt.lock"
: > "$ORCH_LANE_DIR/fmt.lock/owner.$DEAD.1700000000abcdef"
bounded 10 sh "$LANE" run fmt --timeout 0 -- echo STARTED
expect "a dead owner's lock is recovered" 0 "$?"
mkdir -p "$ORCH_LANE_DIR/fmt.lock"
sh -c 'sleep 30; :' orch-lane-holder &
LIVE=$!
PIDS="$PIDS $LIVE"
: > "$ORCH_LANE_DIR/fmt.lock/owner.$LIVE.1700000000abcdef"
bounded 10 sh "$LANE" run fmt --timeout 1 -- echo STARTED
expect "a live owner's lock blocks" 124 "$?"
lacks "a live owner's lock: nothing started" "$(cat "$TMP/bounded.out")" "STARTED"
CASES=$((CASES + 1))
[ -e "$ORCH_LANE_DIR/fmt.lock/owner.$LIVE.1700000000abcdef" ] || fail "a live owner's entry was removed"
kill "$LIVE" 2>/dev/null; wait "$LIVE" 2>/dev/null
rm -rf "$ORCH_LANE_DIR/fmt.lock"
# Something this version did not make is never removed: the run waits for its deadline and names the path.
mkdir -p "$ORCH_LANE_DIR/foreign.lock"
: > "$ORCH_LANE_DIR/foreign.lock/notes.txt"
bounded 10 sh "$LANE" run foreign --timeout 1 -- echo STARTED
expect "a lock directory with foreign content blocks" 124 "$?"
contains "a foreign lock is named on stderr" "$(cat "$TMP/bounded.out")" "foreign.lock"
CASES=$((CASES + 1))
[ -e "$ORCH_LANE_DIR/foreign.lock/notes.txt" ] || fail "foreign content was removed"
rm -rf "$ORCH_LANE_DIR/foreign.lock"
mkdir -p "$TMP/linktarget"
: > "$TMP/linktarget/keep"
ln -s "$TMP/linktarget" "$ORCH_LANE_DIR/link.lock"
bounded 10 sh "$LANE" run link --timeout 1 -- echo STARTED
expect "a symlink where the lock goes blocks" 124 "$?"
CASES=$((CASES + 1))
{ [ -L "$ORCH_LANE_DIR/link.lock" ] && [ "$(ls -A "$TMP/linktarget")" = keep ]; } || fail "a symlinked lock or its target was changed"
rm -f "$ORCH_LANE_DIR/link.lock"
# An empty lock directory has no owner: a run takes it at once.
mkdir -p "$ORCH_LANE_DIR/empty.lock"
bounded 10 sh "$LANE" run empty --timeout 0 -- echo STARTED
expect "an empty lock directory is taken" 0 "$?"

# --- process detection: what ps shows must not hide a holder ------------------------------------------------------
# An exported COLUMNS narrows procps' args column even into a pipe. A live holder whose path is long must still be
# seen as a holder, and a matching process with a long path must still match. (macOS ps ignores COLUMNS when piped, so
# there these cases pass either way; the Linux run is the one that can fail.)
LONGDIR="$TMP/long/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
mkdir -p "$LONGDIR"
ln -s "$(cd "$(dirname "$LANE")" && pwd)/$(basename "$LANE")" "$LONGDIR/orch-lane"
LOG4="$TMP/cols.log"; : > "$LOG4"
sh "$LONGDIR/orch-lane" run cols --timeout 40 -- sh -c "$(hold_cmd H4 "$LOG4")" >/dev/null 2>&1 &
H=$!
PIDS="$PIDS $H"
await 10 'grep -q H4-start "$LOG4"' || fail "the long-path holder never started"
bounded 10 env COLUMNS=40 sh "$LANE" run cols --timeout 2 -- sh -c "echo C4-start >> '$LOG4'; echo C4-end >> '$LOG4'"
expect "a narrow COLUMNS does not hide a live holder" 124 "$?"
touch "$TMP/H4.done"
wait "$H" 2>/dev/null
serial "a narrow COLUMNS" "$LOG4"
ln -s "$(command -v sh)" "$LONGDIR/lanelong"
"$LONGDIR/lanelong" -c 'sleep 30; :' >/dev/null 2>&1 &
LAST=$!
PIDS="$PIDS $LAST"
sleep 0.4
env COLUMNS=40 sh "$LANE" busy --match lanelong >/dev/null 2>&1
expect "a narrow COLUMNS does not hide a matching process" 0 "$?"
stop_fake "$LAST"

# An executable whose path holds a space still matches, under a short name and under one longer than Linux's
# 15-character process name.
mkdir -p "$TMP/sp ace"
for nm in lanespace lanespace-longer-than-fifteen; do
    ln -s "$(command -v sh)" "$TMP/sp ace/$nm"
    "$TMP/sp ace/$nm" -c 'sleep 30; :' >/dev/null 2>&1 &
    LAST=$!
    PIDS="$PIDS $LAST"
    sleep 0.4
    sh "$LANE" busy --match "$nm" >/dev/null 2>&1
    expect "a '$nm' at a path with a space is busy" 0 "$?"
    bounded 10 sh "$LANE" run spc --match "$nm" --timeout 1 -- echo STARTED
    expect "run waits for a '$nm' at a path with a space" 124 "$?"
    stop_fake "$LAST"
done
sh "$LANE" busy --match lanespace >/dev/null 2>&1
expect "control: with those processes gone the lane is free" 1 "$?"

# --- run with stdin closed (cron, launchd, a detached harness) ---------------------------------------------------
# A closed stdin must not end the run before the command starts: the command reads an empty stdin instead.
OUT=$(sh "$LANE" run nostdin --timeout 5 -- sh -c 'echo STARTED; cat; echo "read-rc=$?"' <&- 2>&1); RC=$?
expect "a run with stdin closed runs its command" 0 "$RC"
contains "a run with stdin closed: the command started" "$OUT" "STARTED"
contains "a run with stdin closed: the command reads an empty stdin" "$OUT" "read-rc=0"
lacks "a run with stdin closed: no bad-descriptor error" "$OUT" "Bad file descriptor"
nx "9001 1 /bin/zsh -l"
OUT=$(nxlane run --timeout 5 -- sh -c 'echo NX-STARTED' <&- 2>&1); RC=$?
expect "orch-nx-lane run with stdin closed runs its command" 0 "$RC"
contains "orch-nx-lane run with stdin closed: the command started" "$OUT" "NX-STARTED"
# control: an open stdin still reaches the command
OUT=$(printf 'piped-in\n' | sh "$LANE" run nostdin --timeout 5 -- cat 2>&1)
contains "control: a run passes its stdin to the command" "$OUT" "piped-in"

# --- a signal right after the command starts never leaves it running without the lock ---------------------------
# Seam point spawned: the command has been started and the run has not yet reached its wait. A TERM or HUP there must
# kill the command before the lock is released, so no second run starts beside it. (INT has the same trap, but it can't
# be forced here: the pause runs `sleep` in the foreground, and the shell drops an INT that its foreground child did
# not die of. The SIGINT case above covers INT once the run waits.)
for sig in TERM HUP; do
    rm -f "$SEAMS"/* "$TMP/sig.child"
    seamrun spawned sigl --timeout 40 -- sh -c "echo \$\$ > '$TMP/sig.child'; sleep 30"
    await 10 '[ -e "$SEAMS/spawned.$SP" ] && [ -s "$TMP/sig.child" ]' || fail "SIG$sig: the run never paused after starting its command"
    SC=$(cat "$TMP/sig.child" 2>/dev/null)
    PIDS="$PIDS $SC"
    kill -s "$sig" "$SP" 2>/dev/null
    touch "$SEAMS/spawned.go"
    wait "$SP" 2>/dev/null
    RC=$?
    expect "SIG$sig after the command started: the run's status" 143 "$RC"
    CASES=$((CASES + 1))
    if [ -n "$SC" ] && kill -0 "$SC" 2>/dev/null; then fail "SIG$sig after the command started: the command outlived its run"; kill "$SC" 2>/dev/null; fi
    CASES=$((CASES + 1))
    [ ! -e "$ORCH_LANE_DIR/sigl.lock" ] || fail "SIG$sig after the command started: the lock was left behind"
done
rm -f "$SEAMS"/*
# control: with the seam named but no signal, the run goes on and passes the command's status through
seamrun spawned sigl --timeout 40 -- sh -c 'exit 5'
await 10 '[ -e "$SEAMS/spawned.$SP" ]' || fail "control: the run never paused after starting its command"
touch "$SEAMS/spawned.go"
wait "$SP" 2>/dev/null
expect "control: a paused run resumes and passes the status through" 5 "$?"
rm -f "$SEAMS"/*

# --- the default lock root is the caller's own directory ----------------------------------------------------------
# With ORCH_LANE_DIR unset the lock root is /tmp/orch-lanes-<uid>. Another user who made that path (a directory of
# theirs, or a symlink) could hold the lane or take it from under a run, so a run uses it only when it is a real
# directory the caller owns, and nobody else can write to it. A fake `id` gives each case a uid no account uses, so
# the real lock root is never touched.
REAL_UID=$(id -u)
FAKEID="$TMP/fakeid"
mkdir -p "$FAKEID"
printf '#!/bin/sh\nif [ "${1:-}" = -u ]; then echo "$FAKE_UID"; else exec %s "$@"; fi\n' "$(command -v id)" > "$FAKEID/id"
chmod +x "$FAKEID/id"
defrun() { # defrun <uid> <cmd...>: orch-lane run with the default lock root /tmp/orch-lanes-<uid>
    u=$1; shift
    bounded 10 env -u ORCH_LANE_DIR FAKE_UID="$u" PATH="$FAKEID:$PATH" sh "$LANE" run defroot --timeout 2 -- "$@"
}
perm() { ls -ld "$1" | cut -c1-10; }
U=$((4240000 + $$ % 10000))
ROOTD="/tmp/orch-lanes-$U"
rm -rf "$ROOTD"
defrun "$U" echo STARTED
expect "a missing default lock root is created and used" 0 "$?"
CASES=$((CASES + 1))
[ "$(perm "$ROOTD")" = drwx------ ] || fail "a new default lock root is private to its user: $(perm "$ROOTD")"
chmod 0777 "$ROOTD"
defrun "$U" echo STARTED
expect "an own default lock root that others can write is still used" 0 "$?"
CASES=$((CASES + 1))
case $(perm "$ROOTD") in d????-??-?) ;; *) fail "an own default lock root is made unwritable by others: $(perm "$ROOTD")" ;; esac
rm -rf "$ROOTD"
mkdir -p "$TMP/elsewhere"
ln -s "$TMP/elsewhere" "$ROOTD"
defrun "$U" echo STARTED
expect "a symlink at the default lock root is refused" 1 "$?"
lacks "a symlinked default lock root: nothing started" "$(cat "$TMP/bounded.out")" "STARTED"
contains "a symlinked default lock root is named on stderr" "$(cat "$TMP/bounded.out")" "$ROOTD"
CASES=$((CASES + 1))
{ [ -L "$ROOTD" ] && [ -z "$(ls -A "$TMP/elsewhere")" ]; } || fail "a symlinked default lock root or its target was changed"
rm -f "$ROOTD"
: > "$ROOTD"
defrun "$U" echo STARTED
expect "a file at the default lock root is refused" 1 "$?"
lacks "a file at the default lock root: nothing started" "$(cat "$TMP/bounded.out")" "STARTED"
rm -f "$ROOTD"
if [ "$REAL_UID" = 0 ]; then
    mkdir -m 0777 "$ROOTD"
    chown 65534 "$ROOTD"
    defrun "$U" echo STARTED
    expect "a default lock root another user owns is refused" 1 "$?"
    lacks "a default lock root another user owns: nothing started" "$(cat "$TMP/bounded.out")" "STARTED"
    contains "a default lock root another user owns is named on stderr" "$(cat "$TMP/bounded.out")" "$ROOTD"
    CASES=$((CASES + 1))
    [ -z "$(ls -A "$ROOTD")" ] || fail "nothing is written into a default lock root another user owns"
    rm -rf "$ROOTD"
else
    skip "a default lock root another user owns: needs root to chown"
fi
# control: an explicit ORCH_LANE_DIR is the caller's choice and is used as given, writable by others or not
mkdir -p "$TMP/explicit"
chmod 0777 "$TMP/explicit"
OUT=$(ORCH_LANE_DIR="$TMP/explicit" sh "$LANE" run expl --timeout 2 -- echo STARTED 2>&1)
contains "control: an explicit ORCH_LANE_DIR is used as given" "$OUT" "STARTED"

# --- a killed run's staging directory is swept by a later run -----------------------------------------------------
# A run builds its claim in .stage.<pid>.<stamp><nonce> and removes it on exit; SIGKILL skips that. A later run
# removes a staging directory whose pid is not a live orch-lane run, and leaves a live run's and anything else alone.
# shellcheck disable=SC2010 # the names are plain and ls -A includes the dotfiles a glob would miss
stages() { ls -A "$ORCH_LANE_DIR" | grep -c '^\.stage\.'; }
LOG5="$TMP/sweep.log"; : > "$LOG5"
sh "$LANE" run sweep --timeout 40 -- sh -c "$(hold_cmd S1 "$LOG5")" >/dev/null 2>&1 &
SA=$!
PIDS="$PIDS $SA"
await 10 'grep -q S1-start "$LOG5"' || fail "the sweep holder never started"
sh "$LANE" run sweep --timeout 40 -- echo waiter >/dev/null 2>&1 &
SB=$!
PIDS="$PIDS $SB"
await 10 '[ "$(stages)" -ge 1 ]' || fail "the waiter never staged its claim"
kill -9 "$SB"; wait "$SB" 2>/dev/null
touch "$TMP/S1.done"; wait "$SA" 2>/dev/null
CASES=$((CASES + 1))
[ "$(stages)" -ge 1 ] || fail "control: SIGKILL left no staging directory, so this case proves nothing"
sh "$LANE" run sweep --timeout 5 -- true
expect "a run after a killed waiter" 0 "$?"
CASES=$((CASES + 1))
[ "$(stages)" = 0 ] || fail "a killed waiter's staging directory was not swept: $(ls -A "$ORCH_LANE_DIR")"
# a live run's staging directory, and names that are not a run's, are never swept
sh -c 'sleep 30; :' orch-lane-holder &
LIVE=$!
PIDS="$PIDS $LIVE"
sh -c 'exit 0' & DEADP=$!; wait "$DEADP"
mkdir -p "$ORCH_LANE_DIR/.stage.$LIVE.1700000000abcd/x.lock" "$ORCH_LANE_DIR/.stage.$DEADP.1700000000abcd/x.lock" \
    "$ORCH_LANE_DIR/.stage.notapid/keep" "$ORCH_LANE_DIR/.stage.$DEADP"
sh "$LANE" run sweep --timeout 5 -- true
CASES=$((CASES + 1))
[ -d "$ORCH_LANE_DIR/.stage.$LIVE.1700000000abcd/x.lock" ] || fail "a live run's staging directory was swept"
CASES=$((CASES + 1))
[ ! -e "$ORCH_LANE_DIR/.stage.$DEADP.1700000000abcd" ] || fail "a dead run's staging directory was not swept"
CASES=$((CASES + 1))
{ [ -d "$ORCH_LANE_DIR/.stage.notapid/keep" ] && [ -d "$ORCH_LANE_DIR/.stage.$DEADP" ]; } || fail "a name that is not a run's staging directory was swept"
kill "$LIVE" 2>/dev/null; wait "$LIVE" 2>/dev/null
rm -rf "$ORCH_LANE_DIR"/.stage.*

# --- test_slots_jobs ---------------------------------------------------------------------------------------------
# With --slots N the lane reads busy at N JOBS, not at one matched process. A job is a matched process with no matched
# ancestor, so a launcher and the nx child under it are one job. Fake table: "<pid> <ppid> <argv>".
JL="9001 1 /usr/local/bin/node /w/.pnpm/bin/pnpm nx build a"          # a launcher ...
JC="9002 9001 /usr/local/bin/node /w/node_modules/.bin/nx build a"     # ... and its nx child: one job
JB="9003 1 /usr/local/bin/node /w/node_modules/.bin/nx test b"         # an unrelated second job
rm -f "$TMP/ps-fail"
nx "$JL" "$JC"
OUT=$(nxlane busy 2>&1); RC=$?
expect "slots1_prints_every_match: exit" 0 "$RC"
contains "slots1_prints_every_match: the launcher" "$OUT" "9001 "
contains "slots1_prints_every_match: the child" "$OUT" "9002 "
lacks "slots1: no slots line at the default" "$OUT" "slots:"
OUT=$(nxlane busy --slots 1 2>&1); RC=$?
expect "slots1 explicit: exit" 0 "$RC"
contains "slots1 explicit: the child is still printed" "$OUT" "9002 "
lacks "slots1 explicit: no slots line" "$OUT" "slots:"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
expect "slots2_launcher_child_one_job: exit" 1 "$RC"
contains "slots2_launcher_child_one_job: count" "$OUT" "slots: 1 of 2 in use"
nx "$JL" "$JB"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
expect "slots2_two_jobs_busy: exit" 0 "$RC"
contains "slots2_two_jobs_busy: count" "$OUT" "slots: 2 of 2 in use"
nx "$JL" "$JC" "$JB" "9006 1 /usr/local/bin/node /w/node_modules/.bin/nx lint c"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
expect "slots2 three jobs: exit" 0 "$RC"
contains "slots2 three jobs: count" "$OUT" "slots: 3 of 2 in use"
nx "$JL" "9004 9001 /bin/sh -c x" "9005 9004 /usr/local/bin/node /w/node_modules/.bin/nx build a"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
expect "slots2_through_unmatched_parent: exit" 1 "$RC"
contains "slots2_through_unmatched_parent: one job" "$OUT" "slots: 1 of 2 in use"
# the ancestry can't be read (9005's parent is not in the table): the safe side, so it counts as a job of its own
nx "$JL" "9005 9004 /usr/local/bin/node /w/node_modules/.bin/nx build a"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
expect "slots2 unreadable ancestry reads busier: exit" 0 "$RC"
contains "slots2 unreadable ancestry reads busier: count" "$OUT" "slots: 2 of 2 in use"
nx "9010 1 /bin/zsh -l"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
expect "slots2 nothing running: exit" 1 "$RC"
contains "slots2 nothing running: count" "$OUT" "slots: 0 of 2 in use"
# a failed process check still reads busy, with no count
nx "$JL"
: > "$TMP/ps-fail"
OUT=$(nxlane busy --slots 2 2>&1); RC=$?
rm -f "$TMP/ps-fail"
expect "slots2 failed check reads busy: exit" 0 "$RC"
contains "slots2 failed check says so" "$OUT" "process check failed"
lacks "slots2 failed check prints no count" "$OUT" "slots:"
# wait: free with one job at N=2, held at N=1 and with two jobs (the controls)
nx "$JL" "$JC"
OUT=$(nxlane wait --slots 2 --timeout 1 2>&1); RC=$?
expect "wait_slots2_free_with_one_job: exit" 0 "$RC"
lacks "wait_slots2_free_with_one_job: no waiting line" "$OUT" "waiting"
OUT=$(nxlane wait --timeout 1 2>&1); RC=$?
expect "wait control: the same table at the default times out" 124 "$RC"
contains "wait control: it names the lane as held" "$OUT" "waiting for the lane"
nx "$JL" "$JB"
OUT=$(nxlane wait --slots 2 --timeout 1 2>&1); RC=$?
expect "wait control: two jobs at N=2 time out" 124 "$RC"
# the usage text (printed on an unknown subcommand) lists every subcommand, names-nx included
OUT=$(sh "$NXLANE" bogus 2>&1); RC=$?
expect "usage: an unknown subcommand is exit 2" 2 "$RC"
contains "usage: the usage line lists names-nx" "$OUT" "names-nx"
# usage: a whole number from 1 to 64
for bad in 0 65 x 1.5 -1 ""; do
    OUT=$(nxlane busy --slots "$bad" 2>&1); RC=$?
    expect "slots_usage: --slots '$bad'" 2 "$RC"
    contains "slots_usage: --slots '$bad' names the option" "$OUT" "--slots"
done
OUT=$(sh "$LANE" busy --match lanefake --slots 2>&1); RC=$?
expect "slots_usage: --slots with no value" 2 "$RC"
contains "slots_usage: --slots with no value names the option" "$OUT" "--slots"
for ok in 1 8 64 02; do
    nxlane busy --slots "$ok" >/dev/null 2>&1
    CASES=$((CASES + 1)); [ $? -le 1 ] || fail "slots_usage: --slots $ok is valid"
done

# --- test_slots_run -----------------------------------------------------------------------------------------------
# `run --slots N` takes any free one of N slot locks: <lane>.lock (slot 0, today's name) and <lane>.slot<k>.lock.
# started <log> <tag>...: true when every tag logged its start. ended: the same for ends.
never() { # never <label> <condition>: the condition stays false for a second (a control that nothing started)
    CASES=$((CASES + 1)); if await 1 "$2"; then fail "$1"; fi
}
started() { lg=$1; shift; for t in "$@"; do grep -q "^$t-start$" "$lg" || return 1; done; }
ended() { lg=$1; shift; for t in "$@"; do grep -q "^$t-end$" "$lg" || return 1; done; }
# at most <max> commands run at once, over the whole log
atmost() { # atmost <label> <max> <log>
    CASES=$((CASES + 1))
    awk -v m="$2" '/-start$/ { if (++d > m) bad = 1 } /-end$/ { d-- } END { exit bad }' "$3" || fail "$1: more than $2 ran at once: $(tr '\n' ' ' < "$3")"
}
rm -rf "$ORCH_LANE_DIR"; mkdir -p "$ORCH_LANE_DIR"

# slots2_two_runs_overlap, and its control: the same two runs at the default serialise
SL="$TMP/slots2.log"; : > "$SL"
sh "$LANE" run s2 --slots 2 --timeout 40 -- sh -c "$(hold_cmd A1 "$SL")" >/dev/null 2>&1 &
SA=$!; PIDS="$PIDS $SA"
sh "$LANE" run s2 --slots 2 --timeout 40 -- sh -c "$(hold_cmd A2 "$SL")" >/dev/null 2>&1 &
SB=$!; PIDS="$PIDS $SB"
await 10 'started "$SL" A1 A2'
expect "slots2_two_runs_overlap: both started while both hold" 0 $?
CASES=$((CASES + 1)); [ -d "$ORCH_LANE_DIR/s2.lock" ] && [ -d "$ORCH_LANE_DIR/s2.slot1.lock" ] ||
    fail "slots2_two_runs_overlap: expected s2.lock and s2.slot1.lock, got: $(ls "$ORCH_LANE_DIR" | tr '\n' ' ')"
touch "$TMP/A1.done" "$TMP/A2.done"; wait "$SA" "$SB"
CASES=$((CASES + 1)); [ -z "$(ls -A "$ORCH_LANE_DIR")" ] || fail "slots2_two_runs_overlap: locks left behind: $(ls -A "$ORCH_LANE_DIR")"

SL="$TMP/slots1c.log"; : > "$SL"
sh "$LANE" run s1c --timeout 40 -- sh -c "$(hold_cmd C1 "$SL")" >/dev/null 2>&1 &
SA=$!; PIDS="$PIDS $SA"
await 10 'started "$SL" C1'
sh "$LANE" run s1c --timeout 40 -- sh -c "$(hold_cmd C2 "$SL")" >/dev/null 2>&1 &
SB=$!; PIDS="$PIDS $SB"
never "slots1_still_serialises: the second run started while the first held the lane" 'started "$SL" C2'
touch "$TMP/C1.done"; await 10 'started "$SL" C2'
expect "slots1_still_serialises: the second run starts once the first is done" 0 $?
touch "$TMP/C2.done"; wait "$SA" "$SB"
atmost "slots1_still_serialises" 1 "$SL"

# slots2_three_runs_at_most_two
SL="$TMP/slots3.log"; : > "$SL"
for t in T1 T2 T3; do
    sh "$LANE" run s3 --slots 2 --timeout 60 -- sh -c "$(hold_cmd $t "$SL")" >/dev/null 2>&1 &
    PIDS="$PIDS $!"; eval "S$t=$!"
done
starts() { grep -c -- '-start$' "$SL"; }
await 10 '[ "$(starts)" -ge 2 ]'  # which two win the race is not fixed
expect "slots2_three_runs_at_most_two: two start" 0 $?
never "slots2_three_runs_at_most_two: a third started beside two holders" '[ "$(starts)" -ge 3 ]'
touch "$TMP/$(sed -n '1s/-start$//p' "$SL").done"
await 10 '[ "$(starts)" -ge 3 ]'
expect "slots2_three_runs_at_most_two: the third starts when a slot frees" 0 $?
touch "$TMP/T2.done" "$TMP/T3.done"; wait "$ST1" "$ST2" "$ST3"
atmost "slots2_three_runs_at_most_two" 2 "$SL"
CASES=$((CASES + 1)); [ "$(grep -c -- '-start$' "$SL")" = 3 ] || fail "slots2_three_runs_at_most_two: not all three ran: $(cat "$SL")"

# old_and_new_serialise: main's orch-lane and this one share slot 0's lock name, so at N=1 they exclude each other
mkdir -p "$TMP/old"  # the lane judges a holder alive only if its argv says orch-lane, so the copy keeps that name
if git -C "$HERE" show origin/main:plugins/orchestrator/bin/orch-lane > "$TMP/old/orch-lane" 2>/dev/null && [ -s "$TMP/old/orch-lane" ]; then
    SL="$TMP/mixed.log"; : > "$SL"
    sh "$TMP/old/orch-lane" run mixed --timeout 40 -- sh -c "$(hold_cmd M1 "$SL")" >/dev/null 2>&1 &
    SA=$!; PIDS="$PIDS $SA"
    await 10 'started "$SL" M1'
    sh "$LANE" run mixed --timeout 40 -- sh -c "$(hold_cmd M2 "$SL")" >/dev/null 2>&1 &
    SB=$!; PIDS="$PIDS $SB"
        never "old_and_new_serialise: the new run started beside the old one" 'started "$SL" M2'
    touch "$TMP/M1.done"; await 10 'started "$SL" M2'
    expect "old_and_new_serialise: the new run starts after the old one" 0 $?
    touch "$TMP/M2.done"; wait "$SA" "$SB"
    SL="$TMP/mixed2.log"; : > "$SL"
    sh "$LANE" run mixed --timeout 40 -- sh -c "$(hold_cmd M3 "$SL")" >/dev/null 2>&1 &
    SA=$!; PIDS="$PIDS $SA"
    await 10 'started "$SL" M3'
    sh "$TMP/old/orch-lane" run mixed --timeout 40 -- sh -c "$(hold_cmd M4 "$SL")" >/dev/null 2>&1 &
    SB=$!; PIDS="$PIDS $SB"
        never "old_and_new_serialise: the old run started beside the new one" 'started "$SL" M4'
    touch "$TMP/M3.done"; await 10 'started "$SL" M4'
    expect "old_and_new_serialise: the old run starts after the new one" 0 $?
    touch "$TMP/M4.done"; wait "$SA" "$SB"
else
    skip "old_and_new_serialise: origin/main is not readable here (no git history)"
fi

# slots2_nested_takes_no_slot: a command under `run` that calls `run` again is already inside the lane
OUT=$(sh "$LANE" run nest --slots 2 --timeout 20 -- sh -c "sh '$LANE' run nest --slots 2 --timeout 5 -- ls '$ORCH_LANE_DIR'" 2>&1); RC=$?
expect "slots2_nested_takes_no_slot: exit" 0 "$RC"
CASES=$((CASES + 1)); [ "$(printf '%s\n' "$OUT" | grep -c '^nest.*\.lock$')" = 1 ] ||
    fail "slots2_nested_takes_no_slot: expected exactly one nest lock, got: $OUT"
# ... even when the outer run holds slot 1 and slot 0 is free by then
SL="$TMP/nest.log"; : > "$SL"
sh "$LANE" run nest2 --slots 2 --timeout 40 -- sh -c "$(hold_cmd N1 "$SL")" >/dev/null 2>&1 &
SA=$!; PIDS="$PIDS $SA"
await 10 'started "$SL" N1'
sh "$LANE" run nest2 --slots 2 --timeout 40 -- sh -c "while [ ! -e '$TMP/N2.go' ]; do sleep 0.05; done; sh '$LANE' run nest2 --slots 2 --timeout 5 -- ls '$ORCH_LANE_DIR'" >"$TMP/nest2.out" 2>&1 &
SB=$!; PIDS="$PIDS $SB"
await 10 '[ -d "$ORCH_LANE_DIR/nest2.slot1.lock" ]'
expect "slots2 nested: the outer run holds slot 1" 0 $?
touch "$TMP/N1.done"; wait "$SA"
CASES=$((CASES + 1)); [ ! -d "$ORCH_LANE_DIR/nest2.lock" ] || fail "slots2 nested: slot 0 should be free by now"
touch "$TMP/N2.go"; wait "$SB"
CASES=$((CASES + 1)); [ "$(grep -c '^nest2.*\.lock$' "$TMP/nest2.out")" = 1 ] && grep -q '^nest2.slot1.lock$' "$TMP/nest2.out" ||
    fail "slots2 nested: the inner run must not take the free slot 0: $(cat "$TMP/nest2.out")"

# slots2_dead_slot_recovered: a dead holder's slot is recovered like slot 0's, at once
sh -c 'echo $$' > "$TMP/deadpid2"; DEADP2=$(cat "$TMP/deadpid2")
rm -rf "$ORCH_LANE_DIR"; mkdir -p "$ORCH_LANE_DIR/rec.slot1.lock"
true > "$ORCH_LANE_DIR/rec.slot1.lock/owner.$DEADP2.0x"
SL="$TMP/rec.log"; : > "$SL"
sh "$LANE" run rec --slots 2 --timeout 40 -- sh -c "$(hold_cmd R1 "$SL")" >/dev/null 2>&1 &
SA=$!; PIDS="$PIDS $SA"
await 10 'started "$SL" R1'
T0=$(date +%s)
sh "$LANE" run rec --slots 2 --timeout 20 -- sh -c "echo R2-start >> '$SL'" >/dev/null 2>&1
expect "slots2_dead_slot_recovered: the second run ran" 0 $?
CASES=$((CASES + 1)); [ $(($(date +%s) - T0)) -le 3 ] || fail "slots2_dead_slot_recovered: took $(($(date +%s) - T0))s"
CASES=$((CASES + 1)); grep -q '^R2-start$' "$SL" || fail "slots2_dead_slot_recovered: the second command never ran"
touch "$TMP/R1.done"; wait "$SA"
# control: a LIVE holder's slot 1 is not recovered, so the second run times out
rm -rf "$ORCH_LANE_DIR"; mkdir -p "$ORCH_LANE_DIR/rec2.slot1.lock"
sh -c 'sleep 30; :' orch-lane-holder &
LIVE2=$!; PIDS="$PIDS $LIVE2"
true > "$ORCH_LANE_DIR/rec2.slot1.lock/owner.$LIVE2.0x"
SL="$TMP/rec2.log"; : > "$SL"
sh "$LANE" run rec2 --slots 2 --timeout 40 -- sh -c "$(hold_cmd R3 "$SL")" >/dev/null 2>&1 &
SA=$!; PIDS="$PIDS $SA"
await 10 'started "$SL" R3'
sh "$LANE" run rec2 --slots 2 --timeout 1 -- true >/dev/null 2>&1
expect "slots2 control: with a live slot 1 and slot 0 held, the second run times out" 124 $?
touch "$TMP/R3.done"; wait "$SA"
kill "$LIVE2" 2>/dev/null; wait "$LIVE2" 2>/dev/null

# the process condition under run: fewer than N jobs
start_fake lanefake 30; F1=$LAST
sh "$LANE" run pc --slots 2 --match lanefake --timeout 5 -- echo go >"$TMP/pc.out" 2>&1
expect "slots2 run with one matching job proceeds" 0 $?
contains "slots2 run with one matching job ran its command" "$(cat "$TMP/pc.out")" "go"
start_fake lanefake 30; F2=$LAST
sh "$LANE" run pc --slots 2 --match lanefake --timeout 1 -- echo go >"$TMP/pc.out" 2>&1
expect "slots2 run with two matching jobs times out (control)" 124 $?
lacks "slots2 run with two matching jobs did not run its command" "$(cat "$TMP/pc.out")" "go"
sh "$LANE" run pc --match lanefake --timeout 1 -- echo go >"$TMP/pc.out" 2>&1
expect "slots1 run with one matching job times out (control)" 124 $?
stop_fake "$F1"; stop_fake "$F2"
rm -rf "$ORCH_LANE_DIR"; mkdir -p "$ORCH_LANE_DIR"

# --- test_nx_slots_env --------------------------------------------------------------------------------------------
# orch-nx-lane reads the slot count from ORCH_NX_LANE_SLOTS (set in settings.json `env`): unset or empty is 1, a whole
# number from 1 to 64 otherwise, and anything else is a usage error naming the variable.
nx "$JL" "$JC"
ORCH_NX_LANE_SLOTS=2 nxlane busy >/dev/null 2>&1
expect "nx_slots_env_two: one launcher+child job at 2 slots is free" 1 $?
OUT=$(ORCH_NX_LANE_SLOTS=2 nxlane busy 2>&1)
contains "nx_slots_env_two: busy reports the count" "$OUT" "slots: 1 of 2 in use"
env -u ORCH_NX_LANE_SLOTS PATH="$TMP/psbin:$PATH" ORCH_LANE_TEST_PROC="$TMP/proc" sh "$NXLANE" busy >/dev/null 2>&1
expect "nx_slots_env_default: unset is one slot, so the job holds the lane" 0 $?
# shellcheck disable=SC1007 # an empty value is the case under test
ORCH_NX_LANE_SLOTS= nxlane busy >/dev/null 2>&1
expect "nx_slots_env_default: empty is one slot" 0 $?
ORCH_NX_LANE_SLOTS=1 nxlane busy >/dev/null 2>&1
expect "nx_slots_env_default: 1 is one slot" 0 $?
nx "$JL" "$JB"
ORCH_NX_LANE_SLOTS=2 nxlane busy >/dev/null 2>&1
expect "nx_slots_env_two control: two jobs at 2 slots are busy" 0 $?
ORCH_NX_LANE_SLOTS=3 nxlane busy >/dev/null 2>&1
expect "nx_slots_env_three: two jobs at 3 slots are free" 1 $?
ORCH_NX_LANE_SLOTS=02 nxlane busy >/dev/null 2>&1
expect "nx_slots_env: 02 reads as 2" 0 $?
for bad in 0 65 two 1.5 " 2" "2 " -1 "" ; do
    [ -n "$bad" ] || continue
    OUT=$(ORCH_NX_LANE_SLOTS="$bad" nxlane busy 2>&1); RC=$?
    expect "nx_slots_env_bad: '$bad' (busy)" 2 "$RC"
    contains "nx_slots_env_bad: '$bad' names the variable" "$OUT" "ORCH_NX_LANE_SLOTS"
done
for sub in "wait --timeout 2" "run --timeout 2 -- true"; do
    OUT=$(ORCH_NX_LANE_SLOTS=two nxlane $sub 2>&1); RC=$?
    expect "nx_slots_env_bad: '$sub' refuses a bad value" 2 "$RC"
    contains "nx_slots_env_bad: '$sub' names the variable" "$OUT" "ORCH_NX_LANE_SLOTS"
done
# names-nx is the hook's matcher and takes no slot count: a bad value must not break it
echo "pnpm nx build" | ORCH_NX_LANE_SLOTS=two sh "$NXLANE" names-nx >/dev/null
expect "nx_slots_env: names-nx ignores the variable" 0 $?
# a real run under the nx preset takes one of the slots (two runs overlap at 2, not at the default)
nx "9010 1 /bin/zsh -l"
rm -rf "$ORCH_LANE_DIR"; mkdir -p "$ORCH_LANE_DIR"
SL="$TMP/nxslots.log"; : > "$SL"
ORCH_NX_LANE_SLOTS=2 nxlane run --timeout 40 -- sh -c "$(hold_cmd X1 "$SL")" >/dev/null 2>&1 &
SA=$!; PIDS="$PIDS $SA"
ORCH_NX_LANE_SLOTS=2 nxlane run --timeout 40 -- sh -c "$(hold_cmd X2 "$SL")" >/dev/null 2>&1 &
SB=$!; PIDS="$PIDS $SB"
await 10 'started "$SL" X1 X2'
expect "nx_slots_env: two orch-nx-lane runs overlap at 2 slots" 0 $?
touch "$TMP/X1.done" "$TMP/X2.done"; wait "$SA" "$SB"
rm -rf "$ORCH_LANE_DIR"; mkdir -p "$ORCH_LANE_DIR"

# The help says an empty lock directory is taken: it has no owner, so it holds nothing.
contains "orch-lane help: an empty lock directory is taken" "$(sh "$LANE" --help 2>&1 | tr '\n' ' ' | tr -s ' ')" "An empty directory there has no owner and is taken"

# The help names the pid-not-process-tree limit.
OUT=$(sh "$LANE" --help 2>&1); RC=$?
expect "orch-lane --help exits 0" 0 "$RC"
contains "orch-lane help names the limit" "$OUT" "tracks the command's pid, not its process tree"
contains "orch-lane help says a second run can overlap" "$OUT" "a second run can overlap it"
OUT=$(sh "$NXLANE" --help 2>&1); RC=$?
expect "orch-nx-lane --help exits 0" 0 "$RC"
contains "orch-nx-lane help names the limit" "$OUT" "tracks the command's pid, not its process tree"
# Bad input is one stderr line `<script>: <why>` and exit 2, never the header block: each case is exit 2, nothing on
# stdout, and exactly one stderr line starting with the script's name. `-h` and `--help` print the block on stdout.
one_line_usage() { # one_line_usage <label> <script path> <args...>
    label=$1; script=$2; shift 2
    sh "$script" "$@" </dev/null >"$TMP/uo" 2>"$TMP/ue"; RC=$?
    expect "$label: exit" 2 "$RC"
    CASES=$((CASES + 1)); [ ! -s "$TMP/uo" ] || fail "$label: wrote to stdout"
    CASES=$((CASES + 1)); [ "$(wc -l < "$TMP/ue" | tr -d ' ')" = 1 ] || fail "$label: stderr is not one line: $(cat "$TMP/ue")"
    contains "$label: names the script" "$(cat "$TMP/ue")" "$(basename "$script"): "
}
one_line_usage "orch-lane no subcommand" "$LANE"
one_line_usage "orch-lane unknown subcommand" "$LANE" bogus
one_line_usage "orch-lane unknown option" "$LANE" busy --no-such-flag
one_line_usage "orch-lane unexpected argument" "$LANE" busy one two
for flag in --match --exclude --exclude-word --exclude-regex --match-regex --timeout --port --slots; do
    one_line_usage "orch-lane $flag with no value" "$LANE" busy "$flag"
done
one_line_usage "orch-lane run with no lane name" "$LANE" run
one_line_usage "orch-lane run with no command" "$LANE" run somelane
one_line_usage "orch-nx-lane no subcommand" "$NXLANE"
one_line_usage "orch-nx-lane unknown subcommand" "$NXLANE" bogus
contains "orch-nx-lane unknown subcommand lists names-nx" "$(sh "$NXLANE" bogus 2>&1)" "names-nx"
for script in "$LANE" "$NXLANE"; do
    for flag in -h --help; do
        OUT=$(sh "$script" "$flag" 2>"$TMP/ue"); RC=$?
        expect "$(basename "$script") $flag exits 0" 0 "$RC"
        contains "$(basename "$script") $flag prints the block on stdout" "$OUT" "tracks the command's pid"
        CASES=$((CASES + 1)); [ ! -s "$TMP/ue" ] || fail "$(basename "$script") $flag wrote to stderr"
    done
done
# ... and the other known limits of the process heuristic, in both helps and the skill
SKILL="$HERE/../../orchestrator-nx/skills/nx-lane/SKILL.md"
for doc in "$(sh "$LANE" --help 2>&1)" "$(sh "$NXLANE" --help 2>&1)" "$(tr '\n' ' ' < "$SKILL" | tr -s ' ')"; do
    contains "limits: the lock is the guarantee" "$doc" "own lock is the guarantee between lane runs"
    contains "limits: outside processes are best-effort" "$doc" "is best-effort"
    contains "limits: a renamed title is not seen" "$doc" "renames its title"
    contains "limits: no lock dir shared across uids" "$doc" "shared across users (uids) is not supported"
done
# the nx docs do not claim more than the excludes do: a dev server started with other targets holds the lane
SKILLTEXT=$(tr '\n' ' ' < "$SKILL" | tr -s ' ')
lacks "the skill does not say an idle dev server never holds the lane" "$SKILLTEXT" "never holds the lane"
contains "the skill names the multi-target form that holds the lane" "$SKILLTEXT" "-t serve,lint"
contains "the nx help names the multi-target form that holds the lane" "$(sh "$NXLANE" --help 2>&1)" "-t serve,lint"
contains "the skill says a failed process check reads busy" "$SKILLTEXT" "process check fails"
# the allow-list: both docs name the list, the setting that adds to it, the dash names, the fail-safe and the hidden build
NXHELP=$(sh "$NXLANE" --help 2>&1 | tr '\n' ' ' | tr -s ' ')
for doc in "$NXHELP" "$SKILLTEXT"; do
    lacks "the nx docs do not claim no exclude matches anywhere in the argv" "$doc" "never a fragment anywhere"
    contains "the nx docs name the list" "$doc" "build, format, lint, test and typecheck"
    contains "the nx docs name the setting that adds to it" "$doc" "ORCH_NX_LANE_TARGETS"
    contains "the nx docs say a dash name holds" "$doc" "build-storybook"
    contains "the nx docs name the fail-safe" "$doc" "cannot be read"
    contains "the nx docs name the hidden build's signal" "$doc" "NX_TASK_TARGET_TARGET"
    contains "the nx docs name the watch-mode limit" "$doc" "watch mode"
done

# the positive match: both docs say what counts, and the limits match it
contains "orch-lane help names --match-regex" "$(sh "$LANE" --help 2>&1)" "--match-regex"
for doc in "$NXHELP" "$(printf '%s' "$SKILLTEXT" | tr -d '`')"; do
    contains "the nx docs say only an argv naming nx counts" "$doc" "argv names nx"
    contains "the nx docs name the orphaned-worker limit" "$doc" "outlives its nx process"
    contains "the nx docs name nx watch (free: it runs no listed target itself)" "$doc" "nx watch"
    contains "the nx docs say the holder is named by its cwd" "$doc" "cwd"
    lacks "the nx docs drop the vite/run limit" "$doc" "or run before"
    lacks "the nx docs drop the daemon/nx-mcp path limit" "$doc" "path passed as an argument"
done

# --- lane slots: the docs say how to set the count -----------------------------------------------------------------
REPO="$HERE/../../.."
for doc in "$NXHELP" "$SKILLTEXT" "$(tr '\n' ' ' < "$REPO/docs/reference.md" | tr -s ' ')"; do
    contains "slots docs: the variable" "$doc" "ORCH_NX_LANE_SLOTS"
    contains "slots docs: where it is set" "$doc" "settings.json"
    contains "slots docs: the default" "$doc" "default 1"
done
contains "slots docs: the skill names the trade-off" "$SKILLTEXT" "more memory"
contains "slots docs: the skill says what one job is" "$SKILLTEXT" "a launcher and the nx child"
contains "slots docs: the skill says the wait hook follows the count" "$SKILLTEXT" "wait hook follows the same count"
contains "slots docs: the skill says to restart the sessions" "$SKILLTEXT" "restart the sessions"
contains "slots docs: orch-lane help names --slots" "$(sh "$LANE" --help 2>&1)" "--slots"
SPEC="$REPO/docs/superpowers/specs/2026-11-19-nx-lane-slots-design.md"
CASES=$((CASES + 1)); [ -f "$SPEC" ] || fail "slots docs: the design spec is committed at $SPEC"
contains "slots docs: the spec keeps its status line" "$(cat "$SPEC" 2>/dev/null)" "Status: design"
# the one-at-a-time wording says it is the default, now that the count can be raised
lacks "slots docs: the skill no longer promises one invocation always" "$SKILLTEXT" "one invocation at a time, across every orchestrator"

echo "test_lane: $CASES checks, $FAILS failed, $SKIPS skipped"
[ "$FAILS" -eq 0 ]
