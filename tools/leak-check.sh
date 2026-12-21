#!/bin/sh
# leak-check.sh [--history | --message <file> | --range <file> [--ref <name> <sha>]...] [--canary <file>] | --help
#
# Scans the repo for owner-identifying content. Exit 0 clean, 1 with one
# `where:pattern` line per hit, 2 when the check itself cannot be trusted
# (unreadable or empty pattern file, invalid regex, dead filter).
#
# Patterns: tools/leak-patterns.txt (case-sensitive) plus $LEAK_PATTERNS_PRIVATE
# (case-insensitive). The allowlist tools/leak-allowlist.txt drops generic hits only, never a private one. Both pattern files, the
# allowlist and tools/leak-history-accepted.txt are excluded by path, in the tree
# scan and in the history scan.
#
# --history   also scans every commit message and diff (git log --all -p), merge resolutions
#             included. Author and committer emails are not checked. A diff line is
#             scanned without its leading diff marker. A generic hit listed
#             in tools/leak-history-accepted.txt is dropped.
# --range F   scans only the commits F selects (one revision per line, as `git log --stdin`
#             reads them: <sha> or ^<sha>, at least one without the ^): each commit message,
#             author and committer name and address, diff path and added line, and no tree.
#             A commit with three or more parents is a hit. The pre-push check calls this.
# --ref N S   (with --range, repeatable) also scans the ref name N and, when object S is an
#             annotated tag, its message and tagger.
# --message F scans only file F, as one commit message (a PR title and body), for
#             use before a PR is handed off: squash merge writes them into main.
# In a commit message (--message, and the message lines of --history) the "#N" right
# after a GitHub closing keyword (close, closes, closed, fix, fixes, fixed, resolve,
# resolves, resolved, any case; optional colon; one or more spaces; the keyword a
# whole word, so "prefixes" is not one) is not a hit, and neither is the one trailing
# " (#N)" on the subject; tracked files and diff lines get neither exemption.
# --canary F  the private pattern set must match at least one line of F, or the
#             check fails loudly (a filter that matches nothing proves nothing).
# The pattern files are read from the directory this script lives in, so a copy kept elsewhere
# (the pre-push check runs one taken from origin's main) never reads a branch's own copies.
# A private pattern is never printed: a private hit is reported as <where>:private.
set -u

usage() {
    cat << 'EOF'
Usage: leak-check.sh [--history | --message <file> | --range <file> [--ref <name> <sha>]...] [--canary <file>]
       leak-check.sh --help

Scans the tracked and untracked (not ignored) files for owner-identifying content.

  --history      also scan every commit message and diff (git log --all -p);
                 author and committer emails are not checked;
                 a diff line is scanned without its leading +, - or space;
                 a generic hit already on main and listed in
                 tools/leak-history-accepted.txt is dropped (see that file)
  --message FILE scan only FILE, as one commit message (line 1 the title, then the
                 body): generic and private
                 patterns, the allowlist, and the subject rule (one trailing
                 " (#N)" on the first line is dropped, and so is the "#N" right
                 after a closing keyword such as "Fixes"). Run it on a PR's title and
                 body before the PR is handed off, since squash merge writes both
                 into main. Not combinable with --history; an empty file exits 2
  --range FILE   scan only the commits FILE selects, one revision per line as `git log --stdin` reads
                 them (<sha> or ^<sha>; at least one without the ^): messages, author and committer
                 names and addresses (an address must be a noreply one), diff paths and added lines.
                 No tree scan. A merge's own resolution is scanned; a commit with three or more
                 parents is a hit. Not combinable with --history or --message
  --ref NAME SHA with --range, repeatable: also scan the ref name NAME and, when SHA is an annotated
                 tag, its message and tagger
  --canary FILE  fail unless the private patterns match at least one line of FILE
  -h, --help     print this help and exit 0 without scanning

Patterns: tools/leak-patterns.txt (case-sensitive), plus the file named by
$LEAK_PATTERNS_PRIVATE (case-insensitive). tools/leak-allowlist.txt drops generic
hits only; an entry matching a built-in canary shape exits 2.

tools/leak-history-accepted.txt: one tab-separated line per accepted hit,
"<12-char sha><TAB><message or path><TAB><generic pattern><TAB><reason>". A hit is
dropped only when sha, location and pattern all match; location and reason are scanned. Private-pattern hits are
never dropped. The pattern must be a line of tools/leak-patterns.txt.

Exit: 0 clean; 1 hits, one "where:pattern" line each; 2 the check cannot be
trusted (an unreadable or empty pattern file or message file, an invalid regex or
accepted-hits line, a dead filter).
EOF
}

HISTORY=0
CANARY=""
MESSAGE=""
MESSAGE_SET=0
RANGE=""
REFLIST=""
TAB=$(printf '\t')
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help)
            usage
            exit 0
            ;;
        --history) HISTORY=1 ;;
        --message)
            [ $# -ge 2 ] || {
                echo "leak-check: --message needs a file argument" >&2
                exit 2
            }
            shift
            case $1 in
                '' | -*)
                    echo "leak-check: --message needs a file argument, got: '$1'" >&2
                    exit 2
                    ;;
            esac
            MESSAGE=$1
            MESSAGE_SET=1
            ;;
        --range)
            [ $# -ge 2 ] || {
                echo "leak-check: --range needs a file argument" >&2
                exit 2
            }
            shift
            case $1 in
                '' | -*)
                    echo "leak-check: --range needs a file argument, got: '$1'" >&2
                    exit 2
                    ;;
            esac
            RANGE=$1
            ;;
        --ref)
            [ $# -ge 3 ] || {
                echo "leak-check: --ref needs a name and a sha" >&2
                exit 2
            }
            REFLIST="$REFLIST$2$TAB$3
"
            shift 2
            ;;
        --canary)
            [ $# -ge 2 ] || {
                echo "leak-check: --canary needs a file argument" >&2
                exit 2
            }
            shift
            CANARY=$1
            ;;
        *)
            echo "leak-check: unknown argument: $1" >&2
            exit 2
            ;;
    esac
    shift
done

if [ -n "$RANGE" ]; then
    [ "$HISTORY" -eq 0 ] && [ "$MESSAGE_SET" -eq 0 ] || {
        echo "leak-check: --range cannot be combined with --history or --message" >&2
        exit 2
    }
    case $RANGE in
        /*) ;;
        *) RANGE=$(pwd -P)/$RANGE ;;
    esac
elif [ -n "$REFLIST" ]; then
    echo "leak-check: --ref needs --range" >&2
    exit 2
fi
# The pattern files live beside this script, not under the repository being scanned.
case $0 in
    */*) TOOLS=$(cd "$(dirname "$0")" && pwd -P) || exit 2 ;;
    *) TOOLS=$(pwd -P) ;;
esac
ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || {
    echo "leak-check: not inside a git repository" >&2
    exit 2
}
# A relative LEAK_PATTERNS_PRIVATE is relative to the caller, so resolve it before the cd.
case ${LEAK_PATTERNS_PRIVATE:-} in
    '' | /*) ;;
    *) LEAK_PATTERNS_PRIVATE=$(pwd -P)/$LEAK_PATTERNS_PRIVATE ;;
esac
# Likewise a relative --message file.
if [ "$MESSAGE_SET" -eq 1 ]; then
    [ "$HISTORY" -eq 0 ] || {
        echo "leak-check: --message cannot be combined with --history" >&2
        exit 2
    }
    case $MESSAGE in
        /*) ;;
        *) MESSAGE=$(pwd -P)/$MESSAGE ;;
    esac
fi
cd "$ROOT" || exit 2

GENERIC=$TOOLS/leak-patterns.txt
ALLOW=$TOOLS/leak-allowlist.txt
ACCEPTED=$TOOLS/leak-history-accepted.txt
# The repo-relative names of the same three files: what the scans leave out by path.
GENERIC_REL=tools/leak-patterns.txt
ALLOW_REL=tools/leak-allowlist.txt
ACCEPTED_REL=tools/leak-history-accepted.txt
PRIVATE=${LEAK_PATTERNS_PRIVATE:-}
WORK=$(mktemp -d "${TMPDIR:-/tmp}/leak-check.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail_guard() {
    echo "leak-check: $*" >&2
    exit 2
}

# strip <file> -> patterns, one per line, without comments and blanks
strip() { grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$1" || true; }

[ -r "$GENERIC" ] || fail_guard "missing $GENERIC"
strip "$GENERIC" > "$WORK/generic"
[ -s "$WORK/generic" ] || fail_guard "$GENERIC holds no patterns"
: > "$WORK/allow"
[ -r "$ALLOW" ] && strip "$ALLOW" > "$WORK/allow"

# Accepted history hits: "sha<TAB>location<TAB>pattern<TAB>reason" -> "sha:location:pattern" keys.
: > "$WORK/accepted"
if [ -r "$ACCEPTED" ]; then
    strip "$ACCEPTED" > "$WORK/accepted-lines"
    ACCN=0
    while IFS= read -r line; do
        ACCN=$((ACCN + 1))
        printf '%s\n' "$line" | awk -F'\t' '
            NF != 4 || length($1) != 12 || $1 ~ /[^0-9a-f]/ || $2 == "" || $3 == "" || $4 == "" { exit 1 }'
        [ $? -eq 0 ] || fail_guard "malformed line $ACCN in the accepted-hits file (want sha12, location, pattern, reason, tab-separated)"
    done < "$WORK/accepted-lines"
    awk -F'\t' '{ print $1 ":" $2 ":" $3 }' "$WORK/accepted-lines" > "$WORK/accepted"
    # The pattern field must be a generic pattern, so a private pattern is never written down or exempted here.
    awk -F'\t' '{ print $3 }' "$WORK/accepted-lines" | {
        ACCN=0
        while IFS= read -r p; do
            ACCN=$((ACCN + 1))
            grep -q -x -F -e "$p" "$WORK/generic" || fail_guard "accepted pattern is not a line of the generic patterns (accepted-hits line $ACCN)"
        done
    }
    [ $? -eq 0 ] || exit 2
fi

: > "$WORK/private"
if [ -n "$PRIVATE" ]; then
    [ -r "$PRIVATE" ] || fail_guard "LEAK_PATTERNS_PRIVATE is set but unreadable"
    strip "$PRIVATE" > "$WORK/private"
    [ -s "$WORK/private" ] || fail_guard "LEAK_PATTERNS_PRIVATE holds no patterns"
fi

# Every pattern must be a valid ERE in this grep (exit 2 means a regex error).
for set in generic private allow; do
    PN=0
    while IFS= read -r p; do
        PN=$((PN + 1))
        printf '' | grep -E -e "$p" > /dev/null 2>&1
        if [ $? -gt 1 ]; then
            # A private pattern is never printed, so it is named by its place in the stripped file.
            [ "$set" = private ] && fail_guard "invalid pattern in private set (line $PN of the patterns, comments and blanks not counted)"
            fail_guard "invalid pattern in $set set: $p"
        fi
    done < "$WORK/$set"
done

# Canary for the generic set, built at runtime: each shape must hit, so a grep
# flavour that silently drops a construct (\b, intervals) cannot report clean.
{
    printf '%s\n' "/Use""rs/someone/x"
    printf '%s\n' "/ho""me/someone/x"
    printf '%s\n' "someone""@example.""org"
    printf '%s\n' '$'"12.50"
    printf '%s\n' '$'"1,234"
    printf '%s\n' '$'"5k"
    printf '%s\n' '$'"250"
    printf '%s\n' "ABC""-123"
    printf '%s\n' "see #""77"
    printf '%s\n' "pu""ll/77"
    printf '%s\n' "gh""p_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    printf '%s\n' "github""_pat_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    printf '%s\n' "-----BEGIN RSA PRIV""ATE KEY-----"
    printf '%s\n' "sk-""ant-aaaaaaaaaaaaaaaaaaaa"
    printf '%s\n' "AK""IAAAAAAAAAAAAAAAAA"
    printf '%s\n' "xo""xb-aaaaaaaaaa"
    printf '%s\n' "xa""pp-1-A0123-1234567890-abcdef"
    printf '%s\n' "sk-""ant-api03-aaaaaaaaaaaaaaaaaaaaaaaa"
    printf '%s\n' "AS""IAAAAAAAAAAAAAAAAA"
    printf '%s\n' "xo""xp-aaaaaaaaaa"
    printf '%s\n' "gh""o_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    printf '%s\n' "-----BEGIN OPENSSH PRIV""ATE KEY-----"
} > "$WORK/canary-generic"
CANARY_N=22
n=$(grep -c -E -f "$WORK/generic" "$WORK/canary-generic")
[ "$n" -eq "$CANARY_N" ] || fail_guard "generic patterns matched $n of $CANARY_N canary lines: this grep cannot run them"
# The allowlist drops a hit whose matched text it matches in full, so an entry that matches what a generic pattern
# matches on a canary line silences that whole shape. Such an entry is refused, which catches a blanket entry such as
# ".*" (a narrower entry that silences part of a shape is for review: the file is excluded from the scan by path).
grep -o -E -f "$WORK/generic" "$WORK/canary-generic" > "$WORK/canary-hits"
if [ -s "$WORK/allow" ] && grep -q -x -E -f "$WORK/allow" "$WORK/canary-hits"; then
    fail_guard "an allowlist entry matches a built-in canary shape: it would silence every hit of that shape"
fi

if [ -n "$CANARY" ]; then
    [ -r "$CANARY" ] || fail_guard "canary file unreadable"
    [ -s "$WORK/private" ] || fail_guard "--canary needs LEAK_PATTERNS_PRIVATE"
    grep -q -i -E -f "$WORK/private" "$CANARY" ||
        fail_guard "dead filter: the private patterns match no line of the canary file"
fi

# Paths never scanned.
EXCL="$GENERIC_REL
$ALLOW_REL
$ACCEPTED_REL"
PRIVREL=""
if [ -n "$PRIVATE" ]; then
    PDIR=$(cd "$(dirname "$PRIVATE")" && pwd -P)
    RROOT=$(pwd -P)
    PREL=${PDIR#"$RROOT"}
    case $PDIR in
        "$RROOT"|"$RROOT"/*)
            PRIVREL="${PREL#/}${PREL:+/}$(basename "$PRIVATE")"
            EXCL="$EXCL
$PRIVREL"
            ;;
    esac
fi
# A GitHub closing keyword ("Fixes #N") names this repo's own issue or PR, so in message text the "#N" right after one
# is dropped before matching. Only that token goes: the keyword stays and any other hit on the line still fires. The
# keyword must be a whole word, and "#" follows it after an optional ":" and one or more spaces. Used by the --message
# and --history awk programs only; tracked files and diff lines are never passed through it.
CLOSEKW_AWK='
function strip_closing(line,    out, m, h) {
    # The sentinel " " is the boundary before the first word, and after a stripped token it becomes "0", so a keyword
    # glued to the digits it follows is not a whole word. Case is matched by classes, not tolower(), so RSTART and
    # RLENGTH index the line itself whatever the locale does to a multibyte letter.
    out = ""
    line = " " line
    while (match(line, /[^A-Za-z0-9_]([Cc][Ll][Oo][Ss][Ee][SsDd]?|[Ff][Ii][Xx]([Ee][SsDd])?|[Rr][Ee][Ss][Oo][Ll][Vv][Ee][SsDd]?):? +#[0-9]+/)) {
        m = substr(line, RSTART, RLENGTH)
        h = index(m, "#")
        out = out substr(line, 1, RSTART + h - 2)
        line = "0" substr(line, RSTART + RLENGTH)
    }
    return substr(out line, 2)
}'
is_excluded() { printf '%s\n' "$EXCL" | grep -q -x -F -e "$1"; }

# --- build the corpus: parallel files of "where" and "text" lines -------------
: > "$WORK/where"
: > "$WORK/text"
emit() { # emit <where> reads stdin
    awk -v w="$1" -v wf="$WORK/where" -v tf="$WORK/text" '{ print w >> wf; print $0 >> tf }'
}

if [ "$MESSAGE_SET" -eq 1 ]; then
    # One commit message: the first line is the subject, so one trailing " (#N)" is dropped from it, as in history.
    [ -r "$MESSAGE" ] || fail_guard "message file unreadable: $MESSAGE"
    [ -s "$MESSAGE" ] || fail_guard "message file is empty: $MESSAGE"
    # A PR body edited on the web is often CRLF; a trailing CR would defeat the subject rule, so strip it.
    awk -v wf="$WORK/where" -v tf="$WORK/text" "$CLOSEKW_AWK"'
        { sub(/\r$/, "") }
        NR == 1 { sub(/ [(]#[0-9]+[)]$/, "") }
        { $0 = strip_closing($0) }
        { print "message" >> wf; print $0 >> tf }' "$MESSAGE"
elif [ -n "$RANGE" ]; then
    # Only the commits the range selects are scanned; the working tree is not.
    :
else
    # NUL-separated, so a non-ASCII path is not quoted and skipped. The path itself is scanned too.
    git ls-files -z -c -o --exclude-standard | tr '\0' '\n' > "$WORK/files"
    while IFS= read -r f; do
        [ -f "$f" ] || continue
        is_excluded "$f" && continue
        printf '%s\n' "$f" | emit "$f"
        grep -I -q '' "$f" 2> /dev/null || continue
        emit "$f" < "$f"
    done < "$WORK/files"
    # The accepted file is excluded by path, but its free-text fields are not trusted: scan location and reason.
    [ -s "$WORK/accepted-lines" ] && awk -F'\t' '{ print $2; print $4 }' "$WORK/accepted-lines" | emit "$ACCEPTED_REL"
fi

if [ "$HISTORY" -eq 1 ] || [ -n "$RANGE" ]; then
    # One engine reads the log for both modes. Pinned arguments, because the log is read by shape: the prefixes (the awk
    # reads each path from the " b/" of the diff header, and diff.noprefix and the like would drop it), --text (a
    # `-diff` or `binary` attribute from a tracked .gitattributes otherwise prints "Binary files differ" in place of the
    # lines), --no-ext-diff and --no-textconv (no program from the repo's config or attributes runs), --no-color,
    # --root (log.showRoot=false hides a root commit's diff) and --diff-merges=remerge (a merge's own diff is empty
    # otherwise, so what a resolution adds is never seen). core.quotePath=false keeps a non-ASCII path out of the
    # header's C-quoting. Addresses are read with %ae and %ce, never %aE and %cE, which a tracked .mailmap rewrites.
    LOGARGS="--text --root --no-color --no-show-signature --no-ext-diff --no-textconv --diff-merges=remerge --src-prefix=a/ --dst-prefix=b/"
    LOGFMT='@@COMMIT %H%n@@AE %ae%n@@CE %ce%n@@AN %an%n@@CN %cn%n%w(0,4,4)%B'
    if [ -n "$RANGE" ]; then
        [ -r "$RANGE" ] || fail_guard "range file unreadable"
        grep -v -e '^[[:space:]]*$' "$RANGE" > "$WORK/revs"
        [ -s "$WORK/revs" ] || fail_guard "range file holds no revisions"
        if grep -q -v -E '^\^?[0-9a-f]{40,64}$' "$WORK/revs"; then fail_guard "range file: a line is not a revision (want <sha> or ^<sha>)"; fi
        grep -q -v -e '^\^' "$WORK/revs" || fail_guard "range file holds no positive revision (a line without the ^)"
        SEL="--stdin"
        RANGEMODE=1
    else
        : > "$WORK/revs"
        SEL="--all"
        RANGEMODE=0
    fi
    # The log goes to a file, not a pipe, so git's own exit status is read: a failure ends the check (exit 2) instead
    # of scanning nothing and passing. The commit count is checked too: git can print nothing and exit 0 (an object
    # directory it cannot write for the remerge diff), and an empty corpus would read as clean.
    # shellcheck disable=SC2086 # LOGARGS and SEL are lists of separate options
    git -c core.quotePath=false log $LOGARGS -p $SEL --format="$LOGFMT" < "$WORK/revs" \
        > "$WORK/gitlog" 2> "$WORK/giterr" || {
        hint=""
        grep -q 'diff-merges' "$WORK/giterr" && hint=" (this check needs git 2.36 or newer for --diff-merges=remerge)"
        fail_guard "git log failed: $(tr '\n' ' ' < "$WORK/giterr")$hint"
    }
    grep -v -x 'diff: warning: Skipping remerge-diff for octopus merges[.]' "$WORK/giterr" > "$WORK/giterr2" || true
    [ ! -s "$WORK/giterr2" ] || fail_guard "git log wrote to stderr: $(tr '\n' ' ' < "$WORK/giterr2")"
    # shellcheck disable=SC2086 # SEL is one option
    want=$(git rev-list --count $SEL < "$WORK/revs" 2> "$WORK/giterr") || fail_guard "git rev-list failed: $(tr '\n' ' ' < "$WORK/giterr")"
    got=$(grep -c '^@@COMMIT ' "$WORK/gitlog" || true)
    [ "$got" = "$want" ] || fail_guard "git log showed $got of $want commits: the scan cannot be trusted"
    # A commit with three or more parents has no remerge diff: its content cannot be scanned, so it is refused.
    : > "$WORK/idhits"
    # shellcheck disable=SC2086 # SEL is one option
    git rev-list --min-parents=3 $SEL < "$WORK/revs" > "$WORK/octo" 2> "$WORK/giterr" || fail_guard "git rev-list failed: $(tr '\n' ' ' < "$WORK/giterr")"
    cut -c1-12 "$WORK/octo" | sed 's/$/:octopus-merge/' >> "$WORK/idhits"
    # A NUL byte makes grep treat the rest of its input as binary and print nothing; the scan is by line, so drop them.
    tr -d '\000' < "$WORK/gitlog" > "$WORK/gitlog.clean"
    : > "$WORK/where-pv"
    : > "$WORK/text-pv"
    EXCL="$EXCL" GHC="noreply""@github.com" awk -v rangemode="$RANGEMODE" -v privrel="$PRIVREL" \
        -v wf="$WORK/where" -v tf="$WORK/text" -v pwf="$WORK/where-pv" -v ptf="$WORK/text-pv" -v idf="$WORK/idhits" \
        "$CLOSEKW_AWK"'
            BEGIN { n = split(ENVIRON["EXCL"], a, "\n"); for (i = 1; i <= n; i++) ex[a[i]] = 1; ghc = ENVIRON["GHC"] }
            function emit(w, t) { print w >> wf; print t >> tf }
            function noreply(e) { return (e ~ /@users[.]noreply[.]github[.]com$/) }
            /^@@COMMIT / { sha = substr($2, 1, 12); where = sha ":message"; skip = 0; pv = 0; subj = 1; indiff = 0; hunk = 0; conflict = 0; next }
            # The four identity lines follow the commit line in column 0. Message lines are indented, so none can pass for one.
            !indiff && /^@@(AE|CE|AN|CN) / {
                key = substr($1, 3); val = substr($0, length($1) + 2)
                if (rangemode) {
                    if (key == "AE" && !noreply(val)) print sha ":author-email" >> idf
                    if (key == "CE" && !noreply(val) && val != ghc) print sha ":committer-email" >> idf
                    if (key == "AN") emit(sha ":author", val)
                    if (key == "CN") emit(sha ":committer", val)
                }
                next
            }
            # GitHub squash-merges append " (#N)" to the subject (the first message line). That is this repo'"'"'s own
            # PR number, not a leak, so exactly one trailing one is dropped from the subject; nothing else is.
            # %w(0,4,4) indents every message line by four spaces, and a real diff header starts in column 0, so a message
            # line cannot pass for one. The header test reads the line before the indent is dropped from message lines.
            { hdr = ($0 ~ /^diff --git /) }
            !indiff { sub(/^    /, "") }
            subj { subj = 0; if (where ~ /:message$/) sub(/ [(]#[0-9]+[)]$/, "") }
            # A message line that is not a diff header: the "#N" after a closing keyword is dropped. A real header (col 0,
            # before the first diff line) is left whole, so a path named like a closing keyword is read and labelled intact.
            !indiff && !hdr { $0 = strip_closing($0) }
            # A header is "diff --git a/P b/P" for a change in place, so P is taken by its known length (a path may itself
            # hold " b/"). A rename or copy has two different paths: the first " b/" is then the split.
            hdr {
                rest = substr($0, 12); n = length(rest); path = ""
                if (n % 2 == 1) {
                    l = (n - 5) / 2
                    if (substr(rest, 1, 2) == "a/" && substr(rest, l + 3, 3) == " b/" && substr(rest, 3, l) == substr(rest, l + 6, l)) path = substr(rest, 3, l)
                }
                if (path == "") { i = index($0, " b/"); path = substr($0, i + 3) }
                where = sha ":" path; skip = 0; pv = 0
                if (path in ex) {
                    # The pattern files and the private file are not scanned for generic hits. In a range their added lines
                    # are scanned for private hits, and the private file itself must not be pushed at all.
                    if (rangemode) { pv = 1; if (privrel != "" && path == privrel) print sha ":private-pattern-file" >> idf }
                    else skip = 1
                }
                indiff = 1; hunk = 0; conflict = 0
                # The path is scanned as text too: an empty or renamed file has no content line to carry it.
                if (!skip && !pv) emit(where, path)
                next
            }
            rangemode && indiff {
                # Added lines only. "---" and "+++" are headers only before the first hunk; after it every "+" line is content.
                if ($0 ~ /^@@ /) { hunk = 1; next }
                if (hunk && $0 ~ /^[+]/) {
                    line = substr($0, 2)
                    if (pv) { print where >> pwf; print line >> ptf } else emit(where, line)
                }
                next
            }
            indiff {
                if (!hunk && $0 ~ /^@@ /) hunk = 1
                if (!hunk && $0 ~ /^remerge CONFLICT/) conflict = 1
                # In a conflicted merge the marker lines are removed lines; their labels carry the subjects of the merged
                # commits (and so a squash subject'"'"'s "(#N)"). They are not content.
                if (hunk && conflict && $0 ~ /^-(<<<<<<< |>>>>>>> |[|][|][|][|][|][|][|] |=======$)/) next
                # Inside a diff the first character is the diff marker (+, - or space), not content: left on, a line
                # that starts with a dotted decorator reads as an address. One marker is dropped; message lines are not.
                if ($0 ~ /^[-+ ]/) $0 = substr($0, 2)
            }
            !skip { emit(where, $0) }' "$WORK/gitlog.clean"
    # Ref names are published, and an annotated tag carries a message and a tagger.
    if [ -n "$REFLIST" ]; then
        printf '%s' "$REFLIST" | while IFS="$TAB" read -r rname rsha; do
            printf '%s\n' "$rname" | emit "ref"
            [ "$(git cat-file -t "$rsha" 2> /dev/null)" = tag ] || continue
            git cat-file tag "$rsha" 2> /dev/null | GHC="noreply""@github.com" awk -v wf="$WORK/where" -v tf="$WORK/text" -v idf="$WORK/idhits" '
                BEGIN { ghc = ENVIRON["GHC"] }
                !seen && $0 == "" { seen = 1; next }
                !seen && /^tagger / {
                    line = $0; sub(/^tagger /, "", line)
                    em = line; sub(/^[^<]*</, "", em); sub(/>.*$/, "", em)
                    nm = line; sub(/ *<.*$/, "", nm)
                    print "tagger" >> wf; print nm >> tf
                    if (em !~ /@users[.]noreply[.]github[.]com$/ && em != ghc) print "tag-email" >> idf
                    next
                }
                seen { print "tag-message" >> wf; print $0 >> tf }'
        done
    fi
fi

# --- scan ---------------------------------------------------------------------
scan_set() { # scan_set <patternfile> <case flag or empty> <where file> <text file> <redact: 1 prints "private" for the pattern> <allowlist: 1 applies it>
    [ -s "$1" ] || return 0
    while IFS= read -r p; do
        # -o -n: "lineno:matched text"; the allowlist drops matches in full, for the generic set only.
        grep -o -n $2 -E -e "$p" "$4" 2> /dev/null | while IFS= read -r hit; do
            ln=${hit%%:*}
            txt=${hit#*:}
            if [ "$6" = 1 ] && [ -s "$WORK/allow" ] && printf '%s\n' "$txt" | grep -q -x -E -f "$WORK/allow"; then
                continue
            fi
            shown=$p
            [ "$5" = 1 ] && shown=private
            printf '%s:%s\n' "$(sed -n "${ln}p" "$3")" "$shown"
        done
    done < "$1"
}
# Accepted history hits drop from the generic hits only: a private hit is a real leak and is never exempted.
scan_set "$WORK/generic" "" "$WORK/where" "$WORK/text" 0 1 > "$WORK/hits-generic"
if [ -s "$WORK/accepted" ]; then
    grep -v -x -F -f "$WORK/accepted" "$WORK/hits-generic" > "$WORK/hits"
    [ $? -le 1 ] || fail_guard "cannot filter hits with the accepted-hits file"
else
    cp "$WORK/hits-generic" "$WORK/hits"
fi
scan_set "$WORK/private" "-i" "$WORK/where" "$WORK/text" 1 0 >> "$WORK/hits"
# Added lines of the pattern files in a range: private patterns only (generic patterns are written there on purpose).
[ -s "$WORK/where-pv" ] && scan_set "$WORK/private" "-i" "$WORK/where-pv" "$WORK/text-pv" 1 0 >> "$WORK/hits"
[ -s "$WORK/idhits" ] && cat "$WORK/idhits" >> "$WORK/hits"

if [ -s "$WORK/hits" ]; then
    sort -u "$WORK/hits"
    exit 1
fi
exit 0
