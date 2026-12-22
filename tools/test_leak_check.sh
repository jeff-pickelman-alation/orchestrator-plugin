#!/bin/sh
# Tests for leak-check.sh. Every planted string is assembled at runtime so this
# file never contains a string the check would flag.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
PASS=0
FAIL=0
TMP=$(mktemp -d "${TMPDIR:-/tmp}/leak-test.XXXXXX")
trap 'rm -rf "$TMP"' EXIT INT TERM

# --- planted strings, built by concatenation ---------------------------------
MAC_HOME="/Use""rs/jdoe/work"
LIN_HOME="/ho""me/jdoe/work"
MAIL="jdoe""@example.""com"
MONEY='$'"12""34.50"
TICKET="ABC""-1234"
PRNUM="see #""4321"
PRIV_WORD="zorb""lax"
BAD_ID="jdoe""@corp.example"
GOOD_ID="u+1""@users.noreply.github.com"
DECO="@py""test.mark.skip"
# Token-shaped filler: the prefix, then a body of made-up characters of the length GitHub documents.
FILL36="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
TOK_CLASSIC="gh""p_$FILL36"
TOK_CLASSIC_USER="gh""u_$FILL36"
MIXED="aB3_x9Zq"
MIXED_CLASSIC="aB3x9Zq"
TOK_FINE="github""_pat_${FILL36}${FILL36}_aaaaaaaaaa"
FINE82="${FILL36}${FILL36}aaaaaaaaaa"

# Other credential shapes, assembled at runtime (this file is scanned too).
CRED_KEY="-----BEGIN OPENSSH PRIV""ATE KEY-----"
CRED_PGP="-----BEGIN PGP PRIV""ATE KEY BLOCK-----"
CRED_ANT="sk""-ant-api03-aaaaaaaaaaaaaaaaaaaaaaaaaaaa"
CRED_AWS="AK""IAAAAAAAAAAAAAAAAA"
CRED_SLACK="xo""xb-1234567890-abcdefghij"
CRED_SLACK_APP="xa""pp-1-A0123-1234567890-abcdef"

ok() { PASS=$((PASS + 1)); printf 'ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL %s\n' "$1"; }

# new_repo <name>: a clean repo with the tools copied in and one clean commit.
new_repo() {
    R="$TMP/$1"
    mkdir -p "$R/tools"
    cp "$HERE/leak-check.sh" "$HERE/leak-patterns.txt" "$HERE/leak-allowlist.txt" "$HERE/leak-history-accepted.txt" "$R/tools/"
    (
        cd "$R" || exit 1
        git init -q .
        git config user.email "$GOOD_ID"
        git config user.name "Test"
        git config commit.gpgsign false
        printf 'hello world\n' > README.md
        git add -A
        git commit -q -m "chore: seed"
    )
}

# run <repo> [args...]: sets RC and OUT.
run() {
    r=$1
    shift
    OUT=$(cd "$r" && sh tools/leak-check.sh "$@" 2>&1)
    RC=$?
}

expect() { # expect <name> <rc> [substring]
    name=$1
    want=$2
    sub=${3:-}
    if [ "$RC" -ne "$want" ]; then
        bad "$name (rc=$RC, want $want): $OUT"
        return
    fi
    if [ -n "$sub" ]; then
        case $OUT in
            *"$sub"*) ;;
            *) bad "$name (output lacks '$sub'): $OUT"; return ;;
        esac
    fi
    ok "$name"
}

# no_word <what>: the last run's output (stdout and stderr) does not hold the private word.
no_word() {
    case $OUT in
        *"$PRIV_WORD"*) bad "$1: output holds the private word: $OUT" ;;
        *) ok "$1: the private word is not printed" ;;
    esac
}

sha12() { (cd "$1" && git rev-parse "${2:-HEAD}" | cut -c1-12); }
commit_all() { (cd "$1" && git add -A && git commit -q -m "$2"); }

# --- 1. clean tree -----------------------------------------------------------
new_repo clean
run "$TMP/clean"
expect "clean tree exits 0" 0

# --- 2. private pattern hit (with positive control: absent -> clean) ---------
new_repo priv
printf '%s\n' "$PRIV_WORD" > "$TMP/priv.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/priv.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/priv"
expect "private patterns, nothing planted -> clean" 0
printf 'x %s y\n' "$PRIV_WORD" > "$TMP/priv/notes.md"
run "$TMP/priv"
expect "private pattern hit exits 1 and names the location, not the pattern" 1 "notes.md:private"
no_word "private hit"
case $OUT in *notes.md*) ok "hit names the file" ;; *) bad "hit names the file: $OUT" ;; esac
printf 'x %s y\n' "$(printf '%s' "$PRIV_WORD" | tr a-z A-Z)" > "$TMP/priv/notes.md"
run "$TMP/priv"
expect "private patterns are case-insensitive" 1
unset LEAK_PATTERNS_PRIVATE

# --- 3. generic shapes -------------------------------------------------------
for pair in "macOS home path|$MAC_HOME" "Linux home path|$LIN_HOME" "email|$MAIL" \
    "dollar figure|$MONEY" "ticket key|$TICKET" "PR number|$PRNUM" \
    "classic GitHub token|$TOK_CLASSIC" "classic GitHub user token|$TOK_CLASSIC_USER" \
    "fine-grained GitHub token|$TOK_FINE" \
    "GitHub gho_ token|gh""o_$FILL36" "GitHub ghs_ token|gh""s_$FILL36" "GitHub ghr_ token|gh""r_$FILL36" \
    "classic token, exactly 36 characters|gh""p_$FILL36" \
    "classic token, mixed-case and digit body|gh""p_$(printf '%s' "${FILL36}" | cut -c8-)${MIXED_CLASSIC}" \
    "classic token glued to an underscore word|GH_TOKEN_gh""p_$FILL36" \
    "classic token glued to a letter|token""gh""p_$FILL36" \
    "fine-grained token, exactly 82 characters|github""_pat_$FINE82" \
    "fine-grained token, mixed body with underscore|github""_pat_$(printf '%s' "$FINE82" | cut -c9-)${MIXED}" \
    "private key header|$CRED_KEY" "PGP private key block header|$CRED_PGP" "Anthropic key|$CRED_ANT" \
    "AWS access key id|$CRED_AWS" "Slack bot token|$CRED_SLACK" "Slack app token|$CRED_SLACK_APP"; do
    label=${pair%%|*}
    text=${pair#*|}
    new_repo shape
    printf '%s\n' "$text" > "$TMP/shape/f.txt"
    run "$TMP/shape"
    expect "caught: $label" 1
    rm -rf "$TMP/shape"
done

# placeholders and ordinary text are NOT flagged (negative controls)
new_repo placeholders
{
    printf '%s\n' "path: /Use""rs/<partner>/x and /ho""me/\$USER/y and ~/.claude"
    printf '%s\n' "enc UTF""-8 and SHA""-256 and a shell \$1 \$0 and PORT=8080"
    printf '%s\n' "prefixes only: gh""p_ and gh""o_... and github""_pat_<token> and github""_pat_..."
    printf '%s\n' "prose: PRIVATE KEY alone, BEGIN PUBLIC KEY, sk""-ant- and AK""IA and xo""xb- and xa""pp- bare"
    printf '%s\n' "short bodies: gh""p_${FILL36%a} and github""_pat_${FINE82%a} and gh""p_${FILL36%aaaa}"
} > "$TMP/placeholders/f.txt"
run "$TMP/placeholders"
expect "placeholders and allowlisted names are clean" 0

# --- 4. the patterns and allowlist files may hold the very strings -----------
new_repo selfref
printf '%s\n' "$MAC_HOME" >> "$TMP/selfref/tools/leak-allowlist.txt"
printf '%s\n' "$MAC_HOME" >> "$TMP/selfref/tools/leak-patterns.txt"
commit_all "$TMP/selfref" "chore: tweak lists"
run "$TMP/selfref" --history
expect "pattern/allowlist files inside the tree do not self-flag (tree+history)" 0
printf '%s\n' "$MAC_HOME" > "$TMP/selfref/elsewhere.txt"
run "$TMP/selfref"
expect "control: same string in another file is caught" 1

# private patterns file kept inside the tree is excluded by path
new_repo privin
printf '%s\n' "$PRIV_WORD" > "$TMP/privin/mine.private"
LEAK_PATTERNS_PRIVATE="$TMP/privin/mine.private"
export LEAK_PATTERNS_PRIVATE
run "$TMP/privin"
expect "private patterns file inside the tree is not scanned" 0
printf 'a %s\n' "$PRIV_WORD" > "$TMP/privin/other.txt"
run "$TMP/privin"
expect "control: private pattern still caught elsewhere" 1
unset LEAK_PATTERNS_PRIVATE

# --- 5. history: a leak committed then deleted -------------------------------
new_repo hist
printf 'k %s\n' "$MAIL" > "$TMP/hist/tmp.txt"
commit_all "$TMP/hist" "chore: add"
(cd "$TMP/hist" && git rm -q tmp.txt && git commit -q -m "chore: remove")
run "$TMP/hist"
expect "deleted leak: tree-only scan is clean (control)" 0
run "$TMP/hist" --history
expect "deleted leak: --history catches it" 1
(cd "$TMP/hist" && git commit -q --allow-empty -m "fix: thing $PRNUM")
new_repo histmsg
(cd "$TMP/histmsg" && git commit -q --allow-empty -m "fix: thing $PRNUM")
run "$TMP/histmsg" --history
expect "commit message leak caught by --history" 1

# --- 5-dep. history: a Dependabot-style side branch ----------------------------
# Every Dependabot commit message ends with a sign-off carrying GitHub's public bot address. --history scans every
# branch, so the allowlist must absorb that one address and no other in that position.
DEP_SIGN="Signed-off-by: dependabot[bot] <support""@github.com>"
new_repo depbot
(cd "$TMP/depbot" && git checkout -q -b dependabot/github_actions/actions-abc \
    && git commit -q --allow-empty -m "ci(deps): bump the actions group" -m "$DEP_SIGN")
run "$TMP/depbot" --history
expect "a Dependabot sign-off on a side branch passes --history" 0
new_repo depother
(cd "$TMP/depother" && git checkout -q -b dependabot/github_actions/actions-abc \
    && git commit -q --allow-empty -m "ci(deps): bump the actions group" -m "Signed-off-by: x <someone@exam""ple.org>")
run "$TMP/depother" --history
expect "control: another address in the sign-off position still fails --history" 1 "message:"

# --- 5a. history: a diff line is scanned without its diff marker ---------------
# A top-level dotted decorator line reads as an address only through the "+" or "-" the diff puts in front of it.
new_repo deco_add
printf '%s\ndef t():\n    pass\n' "$DECO" > "$TMP/deco_add/t.py"
commit_all "$TMP/deco_add" "test: add a decorated test"
run "$TMP/deco_add" --history
expect "an added dotted decorator line passes --history" 0
new_repo deco_del
printf '%s\ndef t():\n    pass\n' "$DECO" > "$TMP/deco_del/t.py"
commit_all "$TMP/deco_del" "test: add a decorated test"
printf 'def t():\n    pass\n' > "$TMP/deco_del/t.py"
commit_all "$TMP/deco_del" "test: drop the decorator"
run "$TMP/deco_del" --history
expect "a removed dotted decorator line passes --history" 0
new_repo deco_real
printf '%s %s\n' "$DECO" "$MAIL" > "$TMP/deco_real/t.py"
commit_all "$TMP/deco_real" "test: add a line"
run "$TMP/deco_real" --history
expect "control: a real address after a decorator on the same line is caught" 1
new_repo deco_msg
(cd "$TMP/deco_msg" && git commit -q --allow-empty -m "docs: note" -m "+$DECO")
run "$TMP/deco_msg" --history
expect "control: a message line is not stripped, so its leading + still reads as an address" 1
# A message line that looks like a diff header must not switch diff mode on: it would skip the rest of the message
# (an excluded path) or hide its own line.
HDR_EXCL="diff --""git a/tools/leak-patterns.txt b/tools/leak-patterns.txt"
new_repo hdr_skip
(cd "$TMP/hdr_skip" && git commit -q --allow-empty -m "docs: note" -m "$(printf '%s\n%s' "$HDR_EXCL" "$MAIL")")
run "$TMP/hdr_skip" --history
expect "a message line shaped like a header for an excluded path does not hide the next line" 1
new_repo hdr_self
(cd "$TMP/hdr_self" && git commit -q --allow-empty -m "docs: note" -m "diff --""git a/f b/f $MAIL")
run "$TMP/hdr_self" --history
expect "a message line shaped like a header is itself scanned" 1
new_repo hdr_priv
printf '%s\n' "$PRIV_WORD" > "$TMP/hdr_priv.private"
(cd "$TMP/hdr_priv" && git commit -q --allow-empty -m "docs: note" -m "$(printf '%s\n%s' "$HDR_EXCL" "$PRIV_WORD later")")
LEAK_PATTERNS_PRIVATE="$TMP/hdr_priv.private"
export LEAK_PATTERNS_PRIVATE
run "$TMP/hdr_priv" --history
expect "a private pattern on the line after a header-shaped message line is caught" 1
unset LEAK_PATTERNS_PRIVATE
# The indent that keeps message lines apart from diff lines must not disturb an empty message or a message line that
# already starts with spaces. The six-space header case guards against widening the header test to leading spaces.
new_repo msg_empty
printf '%s\n' "$MAIL" > "$TMP/msg_empty/e.txt"
(cd "$TMP/msg_empty" && git add -A && git commit -q --allow-empty-message -m "")
MSG_EMPTY_SHA=$(sha12 "$TMP/msg_empty")
run "$TMP/msg_empty" --history
expect "a commit with an empty message still has its diff scanned" 1 "$MSG_EMPTY_SHA:e.txt"
new_repo msg_deep
printf '%s\n' "$PRIV_WORD" > "$TMP/msg_deep.private"
(cd "$TMP/msg_deep" && git commit -q --allow-empty --cleanup=verbatim -m "docs: note" -m "      $PRIV_WORD later")
MSG_DEEP_SHA=$(sha12 "$TMP/msg_deep")
LEAK_PATTERNS_PRIVATE="$TMP/msg_deep.private"
export LEAK_PATTERNS_PRIVATE
run "$TMP/msg_deep" --history
expect "a message line with six leading spaces is still scanned, at the message" 1 "$MSG_DEEP_SHA:message"
unset LEAK_PATTERNS_PRIVATE
new_repo msg_deephdr
(cd "$TMP/msg_deephdr" && git commit -q --allow-empty --cleanup=verbatim -m "docs: note" -m "$(printf '      %s\n%s' "$HDR_EXCL" "$MAIL")")
run "$TMP/msg_deephdr" --history
expect "a message line of spaces then header text does not switch diff mode on" 1
# A repo that sets diff.noprefix writes no a/ b/ in its diff headers, which the scan reads the path from.
new_repo noprefix
(cd "$TMP/noprefix" && git config diff.noprefix true && mkdir sub && printf '%s\n' "$MAIL" > sub/n.txt && git add -A && git commit -q -m "docs: add")
NOPREFIX_SHA=$(sha12 "$TMP/noprefix")
run "$TMP/noprefix" --history
expect "diff.noprefix does not change the path the history scan reports" 1 "$NOPREFIX_SHA:sub/n.txt"
# A git failure in the history scan must fail the check (exit 2) with git's message, never read as a clean scan. The
# seam is a git on PATH that fails only for `log` and hands every other call to the real git.
REAL_GIT=$(command -v git)
mkdir -p "$TMP/failgit"
printf '#!/bin/sh\nfor a in "$@"; do\n    if [ "$a" = log ]; then echo "fatal: planted failure" >&2; exit 128; fi\ndone\nexec "%s" "$@"\n' "$REAL_GIT" > "$TMP/failgit/git"
chmod +x "$TMP/failgit/git"
new_repo gitfail
OLD_PATH=$PATH
PATH="$TMP/failgit:$PATH"
run "$TMP/gitfail" --history
HIST_RC=$RC
HIST_OUT=$OUT
run "$TMP/gitfail"
PATH=$OLD_PATH
TREE_RC=$RC
TREE_OUT=$OUT
RC=$HIST_RC
OUT=$HIST_OUT
expect "a failing git log makes --history exit 2 and print git's message" 2 "planted failure"
RC=$TREE_RC
OUT=$TREE_OUT
expect "control: the same git (shim on PATH) does not disturb a tree-only scan" 0
# Non-ASCII, a path that holds " b/", and an unusual prefix config: each hit is located by its real path.
EACUTE=$(printf '\303\251')
new_repo nonascii
printf '%s\n' "$MAIL" > "$TMP/nonascii/$EACUTE.txt"
(cd "$TMP/nonascii" && git add -A && git commit -q -m "docs: add")
NONASCII_SHA=$(sha12 "$TMP/nonascii")
run "$TMP/nonascii" --history
expect "a non-ASCII path is located by its real name" 1 "$NONASCII_SHA:$EACUTE.txt"
new_repo spaceb
mkdir "$TMP/spaceb/x b"
printf '%s\n' "$MAIL" > "$TMP/spaceb/x b/y.txt"
(cd "$TMP/spaceb" && git add -A && git commit -q -m "docs: add")
SPACEB_SHA=$(sha12 "$TMP/spaceb")
run "$TMP/spaceb" --history
expect "a path that contains ' b/' is located by its real name" 1 "$SPACEB_SHA:x b/y.txt"
new_repo srcdst
(cd "$TMP/srcdst" && git config diff.srcPrefix S/ && git config diff.dstPrefix D/ && mkdir sub && printf '%s\n' "$MAIL" > sub/n.txt && git add -A && git commit -q -m "docs: add")
SRCDST_SHA=$(sha12 "$TMP/srcdst")
run "$TMP/srcdst" --history
expect "diff.srcPrefix and diff.dstPrefix do not change the path the scan reports" 1 "$SRCDST_SHA:sub/n.txt"
new_repo col0
printf '%s\n' "$MAIL" > "$TMP/col0/a.txt"
commit_all "$TMP/col0" "docs: add a file"
COL0_SHA=$(sha12 "$TMP/col0")
(cd "$TMP/col0" && git rm -q a.txt && git commit -q -m "docs: drop it")
run "$TMP/col0"
expect "control: a deleted whole-line address is clean in the tree scan" 0
run "$TMP/col0" --history
expect "control: a deleted whole-line address is caught by --history, at its adding commit" 1 "$COL0_SHA:a.txt"

# --- 5b. squash-merge subjects: only a trailing "(#N)" on the subject is allowed in history ---
SQ="(#""12)"
new_repo sq
(cd "$TMP/sq" && git commit -q --allow-empty -m "feat: add the thing $SQ")
run "$TMP/sq" --history
expect "squash subject with a trailing (#N) passes --history" 0
new_repo sqmid
(cd "$TMP/sqmid" && git commit -q --allow-empty -m "fix: see #""12 now")
run "$TMP/sqmid" --history
expect "control: a bare #N mid-subject is still caught" 1
new_repo sqparen
(cd "$TMP/sqparen" && git commit -q --allow-empty -m "fix: $SQ then more")
run "$TMP/sqparen" --history
expect "control: (#N) that is not trailing is still caught" 1
new_repo sqbody
(cd "$TMP/sqbody" && git commit -q --allow-empty -m "feat: add the thing $SQ" -m "refs $SQ")
run "$TMP/sqbody" --history
expect "control: (#N) in the message body is still caught" 1
new_repo sqfile
printf 'notes %s\n' "$SQ" > "$TMP/sqfile/n.txt"
commit_all "$TMP/sqfile" "feat: add notes $SQ"
(cd "$TMP/sqfile" && git rm -q n.txt && git commit -q -m "chore: drop notes")
run "$TMP/sqfile" --history
expect "control: #N in file content is still caught in history" 1
new_repo sqtwo
(cd "$TMP/sqtwo" && git commit -q --allow-empty -m "feat: a (#""11) b $SQ")
run "$TMP/sqtwo" --history
expect "control: only the one trailing (#N) is allowed" 1

# --- 5c. a closing keyword's #N passes in a commit message, never in a file or diff ---
new_repo kwhist
(cd "$TMP/kwhist" && git commit -q --allow-empty -m "fix: do it" -m "Closes #""12")
run "$TMP/kwhist" --history
expect "a history commit message with 'Closes #N' passes --history" 0
new_repo kwhistbad
(cd "$TMP/kwhistbad" && git commit -q --allow-empty -m "fix: do it" -m "Closes #""12 and #""13")
run "$TMP/kwhistbad" --history
expect "control: a second #N on a closing-keyword message line is still caught in history" 1
new_repo kwhistsubj
(cd "$TMP/kwhistsubj" && git commit -q --allow-empty -m "Fixes #""12: do it" -m "Fixes #""3, closes #""4")
run "$TMP/kwhistsubj" --history
expect "a closing keyword's #N passes on a commit subject and twice on a body line in --history" 0
new_repo kwnext
printf 'Fixes #%s\n' "71" > "$TMP/kwnext/n.txt"
(cd "$TMP/kwnext" && git add -A && git commit -q -m "fix: do it" -m "Fixes #""12")
run "$TMP/kwnext" --history
expect "control: a message's keyword exemption does not reach the diff lines of the same commit" 1 ":n.txt:"
new_repo kwfile
printf 'Fixes #%s\n' "71" > "$TMP/kwfile/n.txt"
commit_all "$TMP/kwfile" "chore: add notes"
run "$TMP/kwfile"
expect "control: a tracked file holding 'Fixes #N' still fails the tree scan" 1 "n.txt"
run "$TMP/kwfile" --history
expect "control: a diff line holding 'Fixes #N' still fails --history" 1
new_repo kwhdr
printf 'mail %s\n' "$MAIL" > "$TMP/kwhdr/Fixes #""5.txt"
commit_all "$TMP/kwhdr" "chore: add a file"
run "$TMP/kwhdr" --history
expect "control: a diff header is not message text, so its path keeps its closing keyword and #N" 1 ":Fixes #""5.txt:"

# --- 6. author and committer emails are not checked; the same address in a message still is ---
new_repo ident
(cd "$TMP/ident" && GIT_COMMITTER_EMAIL="$BAD_ID" git -c user.email="$BAD_ID" commit -q --allow-empty -m "chore: x")
run "$TMP/ident" --history
expect "a non-noreply author and committer email passes --history" 0
new_repo ident_msg
(cd "$TMP/ident_msg" && git commit -q --allow-empty -m "chore: x $BAD_ID")
run "$TMP/ident_msg" --history
expect "control: the same address in a commit message is still caught" 1

# --- 7. dead-filter guards ---------------------------------------------------
new_repo guard
printf '# only a comment\n\n' > "$TMP/empty.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/empty.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/guard"
expect "private file with no patterns fails loudly" 2
printf '%s\n' "$PRIV_WORD" > "$TMP/p2.patterns"
printf 'some unrelated corpus line\n' > "$TMP/guard.corpus"
LEAK_PATTERNS_PRIVATE="$TMP/p2.patterns"
run "$TMP/guard" --canary "$TMP/guard.corpus"
expect "pattern file matching no line of the canary corpus fails loudly" 2
printf 'a line with %s inside\n' "$PRIV_WORD" > "$TMP/guard.corpus2"
run "$TMP/guard" --canary "$TMP/guard.corpus2"
expect "control: canary corpus that matches passes the guard" 0
printf '(unclosed\n' > "$TMP/bad.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/bad.patterns"
run "$TMP/guard"
expect "invalid regex in the private file fails loudly" 2
LEAK_PATTERNS_PRIVATE="$TMP/does-not-exist"
run "$TMP/guard"
expect "missing private file fails loudly" 2
run "$TMP/guard" --canary
expect "--canary with no file argument fails loudly" 2 "needs a file"
unset LEAK_PATTERNS_PRIVATE

# --- 7b. --help prints usage and exits 0 without scanning --------------------
new_repo help
printf 'x %s x\n' "$MAIL" > "$TMP/help/leaky.txt"
for flag in --help -h; do
    run "$TMP/help" "$flag"
    expect "$flag exits 0 with usage, even in a leaky tree (no scan ran)" 0 "Usage: leak-check.sh"
    case $OUT in
        *--history*--canary*) ok "$flag names --history and --canary" ;;
        *) bad "$flag usage lacks --history or --canary: $OUT" ;;
    esac
done
run "$TMP/help" --history --help
expect "--help after another flag still prints usage" 0 "Usage: leak-check.sh"
run "$TMP/help"
expect "control: the same leaky tree without --help reports the leak" 1 "leaky.txt"
run "$TMP/help" --bogus
expect "control: an unknown argument still fails loudly" 2 "unknown argument"
OUT=$(cd "$TMP" && sh "$HERE/leak-check.sh" --help 2>&1)
RC=$?
expect "--help works outside a git repository" 0 "Usage: leak-check.sh"

# --- 9. accepted history hits: commit-scoped, generic only --------------------
# The accepted file shipped in the repo holds the real entry; each test repo starts from just its header.
PRPAT=$(grep -F -e '#[0-9]{1,6}' "$HERE/leak-patterns.txt" | head -1)
EMAILPAT=$(grep -F -e '@' "$HERE/leak-patterns.txt" | head -1)
[ -n "$PRPAT" ] && [ -n "$EMAILPAT" ] && ok "the PR-number and email patterns were found in leak-patterns.txt" ||
    bad "could not pick the PR-number and email patterns from leak-patterns.txt"
BODYHIT="builds on the detector merged in #""19"
TAB=$(printf '\t')
# accept <repo> <sha12> <location> <pattern>: append one accepted line.
accept() { printf '%s\t%s\t%s\t%s\n' "$2" "$3" "$4" "test reason" >> "$1/tools/leak-history-accepted.txt"; }

new_repo acc
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc/tools/leak-history-accepted.txt"
(cd "$TMP/acc" && git commit -q --allow-empty -m "feat: add the thing" -m "$BODYHIT")
ACC_SHA=$(sha12 "$TMP/acc")
run "$TMP/acc" --history
expect "control: a body hit with nothing accepted fails --history, naming its commit" 1 "$ACC_SHA:message"
accept "$TMP/acc" "$ACC_SHA" message "$PRPAT"
run "$TMP/acc" --history
expect "an accepted line drops exactly its hit" 0
run "$TMP/acc"
expect "tree scan is clean with an accepted file in the tree (excluded by path)" 0

# the same pattern in another commit still fails, and only that commit is named
(cd "$TMP/acc" && git commit -q --allow-empty -m "feat: another" -m "$BODYHIT")
ACC2_SHA=$(sha12 "$TMP/acc")
run "$TMP/acc" --history
expect "same pattern in another commit still fails" 1 "$ACC2_SHA:message"
case $OUT in *"$ACC_SHA"*) bad "accepted commit reappears in the output: $OUT" ;; *) ok "the accepted commit is not named" ;; esac

# the same pattern in another location of the same commit still fails
new_repo acc_loc
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc_loc/tools/leak-history-accepted.txt"
printf 'x %s\n' "$BODYHIT" > "$TMP/acc_loc/n.txt"
(cd "$TMP/acc_loc" && git add -A && git commit -q -m "feat: both" -m "$BODYHIT")
LOC_SHA=$(sha12 "$TMP/acc_loc")
accept "$TMP/acc_loc" "$LOC_SHA" message "$PRPAT"
run "$TMP/acc_loc" --history
expect "same commit, another location (a file) still fails" 1 "$LOC_SHA:n.txt"
case $OUT in *"$LOC_SHA:message"*) bad "the accepted message hit reappears: $OUT" ;; *) ok "only the accepted location is dropped" ;; esac

# another pattern at the same commit and location still fails
new_repo acc_pat
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc_pat/tools/leak-history-accepted.txt"
(cd "$TMP/acc_pat" && git commit -q --allow-empty -m "feat: two" -m "$BODYHIT $MAIL")
PAT_SHA=$(sha12 "$TMP/acc_pat")
accept "$TMP/acc_pat" "$PAT_SHA" message "$PRPAT"
run "$TMP/acc_pat" --history
expect "same commit and location, another pattern still fails" 1 "$PAT_SHA:message:$EMAILPAT"

# a private hit is never exempted
new_repo acc_priv
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc_priv/tools/leak-history-accepted.txt"
printf '%s\n' "$PRIV_WORD" > "$TMP/accpriv.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/accpriv.patterns"
export LEAK_PATTERNS_PRIVATE
(cd "$TMP/acc_priv" && git commit -q --allow-empty -m "feat: three" -m "$BODYHIT $PRIV_WORD")
PRIV_SHA=$(sha12 "$TMP/acc_priv")
accept "$TMP/acc_priv" "$PRIV_SHA" message "$PRPAT"
run "$TMP/acc_priv" --history
expect "the generic hit is accepted but the private hit in the same message still fails" 1 "$PRIV_SHA:message:private"
no_word "accepted-file private hit"
case $OUT in *"$PRIV_SHA:message:$PRPAT"*) bad "the accepted generic hit reappears: $OUT" ;; *) ok "only the private hit remains" ;; esac
accept "$TMP/acc_priv" "$PRIV_SHA" message "$PRIV_WORD"
run "$TMP/acc_priv" --history
expect "an accepted line naming a private pattern fails loudly (never written down or exempted)" 2 "not a line of"
no_word "accepted line naming a private pattern"
unset LEAK_PATTERNS_PRIVATE

# malformed accepted lines fail loudly
for bad_line in "abc${TAB}message${TAB}$PRPAT${TAB}reason" "${ACC_SHA}${TAB}message${TAB}$PRPAT" \
    "${ACC_SHA}${TAB}message${TAB}$PRPAT${TAB}"; do
    new_repo acc_bad
    printf '%s\n' "$bad_line" >> "$TMP/acc_bad/tools/leak-history-accepted.txt"
    run "$TMP/acc_bad" --history
    expect "malformed accepted line fails loudly" 2 "malformed line"
    rm -rf "$TMP/acc_bad"
done

# the accepted file is excluded by path (its header comments may hold anything); its location and reason are still scanned
new_repo acc_self
printf '# reviewed by %s\n' "$MAIL" >> "$TMP/acc_self/tools/leak-history-accepted.txt"
accept "$TMP/acc_self" "$ACC_SHA" message "$PRPAT"
commit_all "$TMP/acc_self" "chore: accept"
run "$TMP/acc_self" --history
expect "a comment line in the accepted file is excluded by path (tree+history)" 0
new_repo acc_reason
printf '%s\t%s\t%s\t%s\n' "$ACC_SHA" message "$PRPAT" "seen by $MAIL" >> "$TMP/acc_reason/tools/leak-history-accepted.txt"
run "$TMP/acc_reason"
expect "control: a leak in an accepted line's reason is caught in the tree scan" 1 "leak-history-accepted.txt"
new_repo acc_locleak
printf '%s\t%s\t%s\t%s\n' "$ACC_SHA" "$MAC_HOME/x" "$PRPAT" "reason" >> "$TMP/acc_locleak/tools/leak-history-accepted.txt"
run "$TMP/acc_locleak"
expect "control: a leak in an accepted line's location is caught in the tree scan" 1 "leak-history-accepted.txt"

# --- 10. --message: one commit message, before a PR is handed off -------------
new_repo msg
printf 'x %s x\n' "$MAIL" > "$TMP/msg/leaky.txt"
printf 'fix(thing): do it\n\nA clean body.\n' > "$TMP/msg.clean"
run "$TMP/msg" --message "$TMP/msg.clean"
expect "--message passes a clean body, whatever the tree holds (the tree is not scanned)" 0
printf 'fix(thing): do it\n\n%s\n' "$BODYHIT" > "$TMP/msg.bad"
run "$TMP/msg" --message "$TMP/msg.bad"
expect "--message fails a body naming a PR number" 1 "message:$PRPAT"
printf 'fix(thing): do it %s\n\nA clean body.\n' "$SQ" > "$TMP/msg.subj"
run "$TMP/msg" --message "$TMP/msg.subj"
expect "a trailing (#N) on the subject is dropped like a commit subject" 0
printf 'fix(thing): do it\n\nrefs %s\n' "$SQ" > "$TMP/msg.body"
run "$TMP/msg" --message "$TMP/msg.body"
expect "control: (#N) in the body is still caught" 1
printf 'fix(thing) %s: do it\n\nclean\n' "$SQ" > "$TMP/msg.mid"
run "$TMP/msg" --message "$TMP/msg.mid"
expect "control: (#N) that is not trailing on the subject is still caught" 1
printf 'fix: do it\n\nmail %s\n' "$MAIL" > "$TMP/msg.mail"
run "$TMP/msg" --message "$TMP/msg.mail"
expect "--message catches the other generic shapes" 1
printf 'fix: do it\n\nhashes SHA""-256 and UTF""-8\n' | sed 's/""//g' > "$TMP/msg.allow"
run "$TMP/msg" --message "$TMP/msg.allow"
expect "--message applies the allowlist" 0
printf '%s\n' "$PRIV_WORD" > "$TMP/msgpriv.patterns"
printf 'fix: do it\n\nnotes %s\n' "$PRIV_WORD" > "$TMP/msg.priv"
LEAK_PATTERNS_PRIVATE="$TMP/msgpriv.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/msg" --message "$TMP/msg.priv"
expect "--message applies the private patterns" 1 "message:private"
no_word "--message private hit"
run "$TMP/msg" --message "$TMP/msg.clean"
expect "control: the private patterns pass a clean message" 0
unset LEAK_PATTERNS_PRIVATE
# A GitHub closing keyword's own "#N" is the one message-only shape let through: the token, never the line.
H="#"
msgcase() { # msgcase <name> <body line> <expected exit> <label>
    printf 'fix: do it\n\n%s\n' "$2" > "$TMP/msg.$1"
    run "$TMP/msg" --message "$TMP/msg.$1"
    expect "$4" "$3"
}
msgcase kw1 "Fixes ${H}71" 0 "--message lets a closing keyword's #N through (Fixes)"
msgcase kw2 "closes: ${H}3" 0 "--message lets 'closes: #N' through (optional colon)"
msgcase kw3 "Resolved ${H}12" 0 "--message lets 'Resolved #N' through (case-insensitive)"
msgcase kw4 "RESOLVES   ${H}12" 0 "--message lets several spaces before #N through"
msgcase kw5 "see ${H}71" 1 "control: a bare #N after a non-keyword is still caught"
msgcase kw6 "Fixes ${H}71 and ${H}72" 1 "control: a second #N on a closing-keyword line is still caught"
msgcase kw7 "prefix${H}71" 0 "a #N glued to a word was never a hit, and is not one now"
msgcase kw8 "Prefixes ${H}71" 1 "control: a keyword inside a longer word is not a keyword"
msgcase kw9 "Fixes ${H}71, closes ${H}3" 0 "--message lets two closing-keyword tokens on one line through"
msgcase kw10 "Fixes (${H}71)" 1 "control: a parenthesised #N after a keyword is still caught"
msgcase kw11 "Fixes ${H}1fixes ${H}2" 1 "control: a keyword glued to the digits of the token before it is not a keyword"
# tolower() can change a multibyte letter's byte length in a UTF-8 locale (macOS awk), which would skew the offsets.
WIDE=$(printf '\310\272\310\272')
LC_ALL=en_US.UTF-8 msgcase kw12 "$WIDE Fixes ${H}1 ${H}2" 1 "control: multibyte letters before a keyword do not hide a later #N (UTF-8 locale)"
printf 'fix: do it\n\nFixes %s and mail %s\n' "${H}71" "$MAIL" > "$TMP/msg.kwmail"
run "$TMP/msg" --message "$TMP/msg.kwmail"
expect "control: another hit on a closing-keyword line still fires" 1
printf 'Fixes %s: do it\n\nclean\n' "${H}71" > "$TMP/msg.kwsubj"
run "$TMP/msg" --message "$TMP/msg.kwsubj"
expect "--message lets a closing keyword's #N through on the subject too" 0
: > "$TMP/msg.empty"
run "$TMP/msg" --message "$TMP/msg.empty"
expect "an empty message file fails loudly" 2 "empty"
run "$TMP/msg" --message "$TMP/msg.nope"
expect "an unreadable message file fails loudly" 2 "unreadable"
run "$TMP/msg" --message
expect "--message with no file argument fails loudly" 2 "needs a file"
OUT=$(cd "$TMP/msg" && sh tools/leak-check.sh --message "" 2>&1)
RC=$?
expect "--message with an empty value fails loudly, not a silent tree scan" 2 "needs a file"
run "$TMP/msg" --message --history
expect "--message does not swallow a following flag as its file" 2 "needs a file"
printf 'fix(thing): do it %s\r\n\r\nA clean body.\r\n' "$SQ" > "$TMP/msg.crlf"
run "$TMP/msg" --message "$TMP/msg.crlf"
expect "a CRLF message file: the subject (#N) is still dropped" 0
printf 'fix(thing): do it\r\n\r\n%s\r\n' "$BODYHIT" > "$TMP/msg.crlfbad"
run "$TMP/msg" --message "$TMP/msg.crlfbad"
expect "control: a CRLF message file with a body hit still fails" 1
run "$TMP/msg" --history --message "$TMP/msg.clean"
expect "--message with --history fails loudly" 2 "cannot be combined"
OUT=$(cd "$TMP/msg" && cp "$TMP/msg.bad" rel.msg && sh tools/leak-check.sh --message rel.msg 2>&1)
RC=$?
expect "a relative --message path resolves against the caller's directory" 1 "message:"
rm -f "$TMP/msg/rel.msg"
OUT=$(cd "$TMP/msg/tools" && sh leak-check.sh --message "$TMP/msg.bad" 2>&1)
RC=$?
expect "--message works from a subdirectory" 1 "message:"
run "$TMP/msg" --help
case $OUT in *--message*) ok "--help documents --message" ;; *) bad "--help lacks --message: $OUT" ;; esac
case $OUT in *leak-history-accepted*) ok "--help documents the accepted-hits file" ;; *) bad "--help lacks the accepted file: $OUT" ;; esac

# --- 8. file names, relative private path, interruption ------------------------
new_repo names
printf '%s\n' "$PRIV_WORD" > "$TMP/p3.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/p3.patterns"
export LEAK_PATTERNS_PRIVATE
printf 'clean body\n' > "$TMP/names/notes-for-$PRIV_WORD.md"
run "$TMP/names"
expect "a leak in a file name is caught" 1 "$PRIV_WORD"
rm -f "$TMP/names/notes-for-$PRIV_WORD.md"
printf 'caf\303\251 body\n' > "$TMP/names/caf$(printf '\303\251').md"
printf '%s\n' "$PRIV_WORD" > "$TMP/names/zz$(printf '\303\251').txt"
run "$TMP/names"
expect "a leak inside a non-ASCII path is scanned, not skipped" 1 ":private"
rm -f "$TMP/names/zz"*.txt
run "$TMP/names"
expect "control: same repo without the planted word is clean" 0
RELDIR="$TMP/names/sub"
mkdir -p "$RELDIR"
printf '%s\n' "$PRIV_WORD" > "$RELDIR/rel.patterns"
printf 'x %s x\n' "$PRIV_WORD" > "$TMP/names/leaky.txt"
OUT=$(cd "$RELDIR" && LEAK_PATTERNS_PRIVATE=rel.patterns sh ../tools/leak-check.sh 2>&1)
RC=$?
[ "$RC" -eq 1 ] && ok "relative LEAK_PATTERNS_PRIVATE resolves against the caller's directory" || bad "relative private path (rc=$RC: $OUT)"
unset LEAK_PATTERNS_PRIVATE

# An interrupted scan must not report clean. A fake git stalls the file listing so the signal lands mid-scan.
new_repo sig
mkdir -p "$TMP/fakebin"
REAL_GIT=$(command -v git)
cat > "$TMP/fakebin/git" <<EOF
#!/bin/sh
if [ "\$1" = ls-files ]; then sleep 2; exit 0; fi
exec "$REAL_GIT" "\$@"
EOF
chmod +x "$TMP/fakebin/git"
# (a background job ignores SIGINT in a non-interactive sh, so only TERM can be driven here; INT shares the handler form.)
# shellcheck disable=SC2043 # one signal is driven here; the loop keeps the shape for a second one
for sig in TERM; do
    (cd "$TMP/sig" && PATH="$TMP/fakebin:$PATH" exec sh tools/leak-check.sh > /dev/null 2>&1) &
    pid=$!
    sleep 0.7
    kill -$sig $pid 2> /dev/null
    wait $pid
    RC=$?
    [ "$RC" -ne 0 ] && ok "SIG$sig mid-scan does not exit clean (rc=$RC)" || bad "SIG$sig mid-scan exited 0"
done

# --- 11. the pushed range: --range, the pre-push check, the installer and its shim ---------------------------------
# These sections run with no user or system git config (a caller's tag.gpgSign, core.hooksPath, color.ui or diff driver
# would otherwise change the results) and with no inherited private patterns unless a case sets them.
GIT_CONFIG_GLOBAL=/dev/null
GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL GIT_CONFIG_NOSYSTEM
unset LEAK_PATTERNS_PRIVATE
ZEROS=0000000000000000000000000000000000000000
GHC_ID="noreply""@github.com"
BOT_ID="12345+rel[bot]@users.noreply.github.com"
USERS_DIR="Use""rs"

# put <repo> <path> <content> <message>: write a file and commit it.
put() {
    mkdir -p "$(dirname "$1/$2")"
    printf '%s\n' "$3" > "$1/$2"
    (cd "$1" && git add -A && git commit -q -m "$4")
}
head_of() { (cd "$1" && git rev-parse "${2:-HEAD}"); }
# revs <file> <rev>...: a rev file; a leading ^ is passed through.
revs() { f=$1; shift; printf '%s\n' "$@" > "$f"; }
# rr <repo> <rev>...: run --range over the revs.
rr() {
    r=$1
    shift
    revs "$TMP/revfile" "$@"
    run "$r" --range "$TMP/revfile"
}
# in the repo's own directory, run a git command
g() { r=$1; shift; (cd "$r" && git "$@"); }

# --- 11a. --range scans exactly the range ------------------------------------
new_repo rg
BASE=$(head_of "$TMP/rg")
put "$TMP/rg" leak.txt "k $MAIL" "chore: add"
TIP=$(head_of "$TMP/rg")
RGBASE=$BASE
rr "$TMP/rg" "$TIP" "^$BASE"
expect "--range: an added leak in the range exits 1 and names commit and path" 1 "$(echo "$TIP" | cut -c1-12):leak.txt"
rr "$TMP/rg" "$TIP" "^$TIP"
expect "--range: the same leak outside the range is not scanned (control)" 0
put "$TMP/rg" ok.txt "clean" "chore: clean"
TIP2=$(head_of "$TMP/rg")
rr "$TMP/rg" "$TIP2" "^$TIP"
expect "--range: a clean commit above a leaking one is clean" 0
# the removed line of a fix is not scanned; --history still reads it (control)
g "$TMP/rg" rm -q leak.txt
g "$TMP/rg" commit -q -m "fix: remove it"
FIX=$(head_of "$TMP/rg")
rr "$TMP/rg" "$FIX" "^$TIP"
expect "--range: a commit that only removes a leak is clean" 0
run "$TMP/rg" --history
expect "--history control: the removed leak is still reported" 1
# a message leak, with the closing keyword and subject exemptions of the other modes
new_repo rgm
BASE=$(head_of "$TMP/rgm")
g "$TMP/rgm" commit -q --allow-empty -m "fix: thing $PRNUM"
rr "$TMP/rgm" "$(head_of "$TMP/rgm")" "^$BASE"
expect "--range: a leak in a commit message exits 1" 1 ":message"
g "$TMP/rgm" reset -q --hard "$BASE"
g "$TMP/rgm" commit -q --allow-empty -m "fix: thing (#""12)" -m "Fixes #""13"
rr "$TMP/rgm" "$(head_of "$TMP/rgm")" "^$BASE"
expect "--range: a subject (#N) and a closing keyword's #N pass" 0
# an added line that starts with "++" is content, not a header
new_repo rgp
BASE=$(head_of "$TMP/rgp")
put "$TMP/rgp" trace.txt "++ curl $MAIL" "docs: trace"
rr "$TMP/rgp" "$(head_of "$TMP/rgp")" "^$BASE"
expect "--range: an added line starting with ++ is scanned" 1 ":trace.txt"
# a path is scanned even when the file is empty or only renamed
new_repo rgn
BASE=$(head_of "$TMP/rgn")
mkdir -p "$TMP/rgn/docs/$USERS_DIR/jdoe"
: > "$TMP/rgn/docs/$USERS_DIR/jdoe/empty.txt"
g "$TMP/rgn" add -A
g "$TMP/rgn" commit -q -m "docs: empty"
rr "$TMP/rgn" "$(head_of "$TMP/rgn")" "^$BASE"
expect "--range: the path of a new empty file is scanned" 1 "empty.txt"
g "$TMP/rgn" reset -q --hard "$BASE"
put "$TMP/rgn" plain.txt "text" "docs: plain"
MID=$(head_of "$TMP/rgn")
mkdir -p "$TMP/rgn/docs/$USERS_DIR/jdoe"
g "$TMP/rgn" mv plain.txt "docs/$USERS_DIR/jdoe/plain.txt"
g "$TMP/rgn" commit -q -m "docs: rename"
rr "$TMP/rgn" "$(head_of "$TMP/rgn")" "^$MID"
expect "--range: a rename to a leaking path is scanned" 1 "plain.txt"
run "$TMP/rgn" --history
expect "--history: the same paths are reported" 1 "plain.txt"

# --- 11b. data on the branch cannot hide content ------------------------------
new_repo rga
BASE=$(head_of "$TMP/rga")
printf 'notes.md -diff\n' > "$TMP/rga/.gitattributes"
printf 'x %s\n' "$MAIL" > "$TMP/rga/notes.md"
g "$TMP/rga" add -A
g "$TMP/rga" commit -q -m "docs: notes"
rr "$TMP/rga" "$(head_of "$TMP/rga")" "^$BASE"
expect "--range: a -diff attribute does not hide an added line" 1 ":notes.md"
run "$TMP/rga" --history
expect "--history: a -diff attribute does not hide an added line" 1
new_repo rgz
BASE=$(head_of "$TMP/rgz")
printf 'line one\nline two %s\0junk\nline three %s\n' "$MAIL" "$MAIL" > "$TMP/rgz/bin.dat"
g "$TMP/rgz" add -A
g "$TMP/rgz" commit -q -m "chore: data"
rr "$TMP/rgz" "$(head_of "$TMP/rgz")" "^$BASE"
expect "--range: a NUL byte in a file does not end the scan of its other lines" 1 ":bin.dat"
new_repo rgc
BASE=$(head_of "$TMP/rgc")
g "$TMP/rgc" config color.ui always
put "$TMP/rgc" c.txt "k $MAIL" "chore: add"
rr "$TMP/rgc" "$(head_of "$TMP/rgc")" "^$BASE"
expect "--range: color.ui=always does not hide headers or turn removed lines into message lines" 1 ":c.txt"
# an external diff driver and a textconv filter are not run
new_repo rgd
BASE=$(head_of "$TMP/rgd")
printf 'd.txt diff=fake\n' > "$TMP/rgd/.gitattributes"
g "$TMP/rgd" config diff.fake.command "true"
g "$TMP/rgd" config diff.fake.textconv "true"
printf 'x %s\n' "$MAIL" > "$TMP/rgd/d.txt"
g "$TMP/rgd" add -A
g "$TMP/rgd" commit -q -m "chore: d"
rr "$TMP/rgd" "$(head_of "$TMP/rgd")" "^$BASE"
expect "--range: an external diff driver and a textconv filter are not run" 1 ":d.txt"
# log.showRoot=false must not hide a root commit's added lines
new_repo rgr
g "$TMP/rgr" config log.showRoot false
printf 'x %s\n' "$MAIL" > "$TMP/rgr/r.txt"
g "$TMP/rgr" add -A
g "$TMP/rgr" commit -q --amend --no-edit
rr "$TMP/rgr" "$(head_of "$TMP/rgr")"
expect "--range: log.showRoot=false does not hide a root commit's added lines" 1 ":r.txt"
# diff.external must not run a program from the repo's config
new_repo rge
BASE=$(head_of "$TMP/rge")
g "$TMP/rge" config diff.external true
put "$TMP/rge" e.txt "k $MAIL" "chore: e"
rr "$TMP/rge" "$(head_of "$TMP/rge")" "^$BASE"
expect "--range: diff.external does not hide an added line" 1 ":e.txt"
# a tracked .mailmap must not rewrite the address that is checked
new_repo rgmm
BASE=$(head_of "$TMP/rgmm")
printf '%s <%s>\n' "Test" "$GOOD_ID" > "$TMP/rgmm/.mailmap"
printf '%s\n' "x" > "$TMP/rgmm/x.txt"
g "$TMP/rgmm" add -A
g "$TMP/rgmm" -c user.email="$BAD_ID" commit -q -m "chore: mailmap"
rr "$TMP/rgmm" "$(head_of "$TMP/rgmm")" "^$BASE"
expect "--range: a .mailmap on the branch does not rewrite a bad address into a good one" 1 "author-email"

# --- 11c. merge commits: the resolution is scanned, in both modes --------------
# mk_merge <name> <resolution>: a conflicted merge of "side" into "trunk" resolved to <resolution>.
mk_merge() {
    new_repo "$1"
    r="$TMP/$1"
    put "$r" f.txt base "chore: base"
    MBASE=$(head_of "$r")
    g "$r" checkout -q -b trunk
    g "$r" checkout -q -b side
    put "$r" f.txt side "feat: side thing (#""12)"
    g "$r" checkout -q trunk
    put "$r" f.txt trunk "feat: trunk thing (#""13)"
    g "$r" merge side > /dev/null 2>&1
    printf '%s\n' "$2" > "$r/f.txt"
    g "$r" add f.txt
    g "$r" commit -q -m "chore: merge side"
    MTIP=$(head_of "$r")
}
mk_merge mg "resolved by $MAIL"
rr "$TMP/mg" "$MTIP" "^$MBASE"
expect "--range: a conflict resolution that holds a leak exits 1, located at the merge" 1 "$(echo "$MTIP" | cut -c1-12):f.txt"
mk_merge mgh "resolved by $MAIL"
g "$TMP/mgh" checkout -q -b later
printf 'clean\n' > "$TMP/mgh/f.txt"
g "$TMP/mgh" commit -q -am "fix: clean"
run "$TMP/mgh" --history
case $OUT in *"$(echo "$MTIP" | cut -c1-12):f.txt"*) ok "--history: the leak is also located at the merge commit" ;; *) bad "--history: no hit at the merge: $OUT" ;; esac
mk_merge mgc "resolved cleanly"
rr "$TMP/mgc" "$MTIP" "^$MBASE"
expect "--range: a conflict resolved cleanly is clean (the (#N) in the marker labels is not a hit)" 0
run "$TMP/mgc" --history
expect "--history: the marker labels of a clean resolution are not scanned (control for the planted case above)" 0
# an octopus merge is refused: remerge cannot show it
new_repo mo
put "$TMP/mo" f.txt base "chore: base"
OBASE=$(head_of "$TMP/mo")
g "$TMP/mo" checkout -q -b trunk
for b in a b c; do
    g "$TMP/mo" checkout -q -b "br$b" trunk
    put "$TMP/mo" "$b.txt" "$b" "feat: $b"
done
g "$TMP/mo" checkout -q trunk
g "$TMP/mo" merge --no-commit bra brb brc > /dev/null 2>&1
printf 'k %s\n' "$MAIL" > "$TMP/mo/evil.txt"
g "$TMP/mo" add -A
g "$TMP/mo" commit -q -m "chore: octopus"
OTIP=$(head_of "$TMP/mo")
rr "$TMP/mo" "$OTIP" "^$OBASE"
expect "--range: an octopus merge is refused" 1 "$(echo "$OTIP" | cut -c1-12):octopus-merge"
run "$TMP/mo" --history
expect "--history: an octopus merge is refused" 1 "octopus-merge"

# --- 11d. a log that shows nothing is never a clean scan -----------------------
mkdir -p "$TMP/emptygit"
printf '#!/bin/sh\nfor a in "$@"; do\n    if [ "$a" = log ]; then exit 0; fi\ndone\nexec "%s" "$@"\n' "$REAL_GIT" > "$TMP/emptygit/git"
chmod +x "$TMP/emptygit/git"
PATH="$TMP/emptygit:$PATH"
rr "$TMP/rg" "$TIP" "^$RGBASE"
PATH=$OLD_PATH
expect "--range: a git log that prints nothing and exits 0 exits 2" 2 "git log"
RC=$(cd "$TMP/rg" && PATH="$TMP/emptygit:$PATH" sh tools/leak-check.sh --history > /dev/null 2>&1; echo $?)
[ "$RC" -eq 2 ] && ok "--history: a git log that prints nothing and exits 0 exits 2" || bad "--history: empty log read as rc=$RC"
# a git that cannot do remerge says so, with git's own message plus the version hint
mkdir -p "$TMP/oldgit"
printf '#!/bin/sh\nfor a in "$@"; do\n    case $a in --diff-merges=*) echo "fatal: invalid argument to --diff-merges" >&2; exit 128 ;; esac\ndone\nexec "%s" "$@"\n' "$REAL_GIT" > "$TMP/oldgit/git"
chmod +x "$TMP/oldgit/git"
RC=$(cd "$TMP/rg" && PATH="$TMP/oldgit:$PATH" sh tools/leak-check.sh --history > "$TMP/old.out" 2>&1; echo $?)
OUT=$(cat "$TMP/old.out")
expect "a git without --diff-merges=remerge exits 2 and names git 2.36" 2 "2.36"

# --- 11e. --range input checks --------------------------------------------------
revs "$TMP/revfile" "^$BASE"
run "$TMP/rg" --range "$TMP/revfile"
expect "--range: a file with no positive rev exits 2" 2 "positive"
printf '\n\n' > "$TMP/revfile"
run "$TMP/rg" --range "$TMP/revfile"
expect "--range: a blank file exits 2" 2
revs "$TMP/revfile" "not-a-sha"
run "$TMP/rg" --range "$TMP/revfile"
expect "--range: a line that is not a sha exits 2" 2
run "$TMP/rg" --range "$TMP/does-not-exist"
expect "--range: a missing file exits 2" 2
revs "$TMP/revfile" "$TIP"
run "$TMP/rg" --range "$TMP/revfile" --history
expect "--range cannot be combined with --history" 2
run "$TMP/rg" --range "$TMP/revfile" --message "$TMP/revfile"
expect "--range cannot be combined with --message" 2

# --- 11f. identities and tags ---------------------------------------------------
# id_commit <name> <author email> <committer email> [<author name>]
id_commit() {
    new_repo "$1"
    IBASE=$(head_of "$TMP/$1")
    (cd "$TMP/$1" && GIT_AUTHOR_EMAIL=$2 GIT_COMMITTER_EMAIL=$3 GIT_AUTHOR_NAME=${4:-Test} git commit -q --allow-empty -m "chore: id")
    ITIP=$(head_of "$TMP/$1")
    rr "$TMP/$1" "$ITIP" "^$IBASE"
}
id_commit id1 "$BAD_ID" "$GOOD_ID"
expect "identity: a corporate author address exits 1 and names the field, not the address" 1 "$(echo "$ITIP" | cut -c1-12):author-email"
case $OUT in *"$BAD_ID"*) bad "the address is printed: $OUT" ;; *) ok "identity: the address is not printed" ;; esac
id_commit id2 "$GOOD_ID" "$BAD_ID"
expect "identity: a corporate committer address exits 1" 1 "committer-email"
id_commit id3 "$GHC_ID" "$GOOD_ID"
expect "identity: GitHub's committer address is not an author address" 1 "author-email"
id_commit id4 "$GOOD_ID" "$GHC_ID"
expect "identity: GitHub's committer address is a committer address (control)" 0
id_commit id5 "$BOT_ID" "$BOT_ID"
expect "identity: a bot's noreply address passes as author and committer (control)" 0
printf '%s\n' "$PRIV_WORD" > "$TMP/idpriv.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/idpriv.patterns"
export LEAK_PATTERNS_PRIVATE
id_commit id6 "$GOOD_ID" "$GOOD_ID" "Mr $PRIV_WORD"
expect "identity: an author name goes through the private patterns" 1 ":author:private"
no_word "author name hit"
unset LEAK_PATTERNS_PRIVATE
id_commit id7 "$GOOD_ID" "$GOOD_ID" "Mr $PRIV_WORD"
expect "identity: the same name is clean without the private patterns (control)" 0
run "$TMP/id1" --history
expect "--history still does not read addresses (section 6 stays true)" 0
# annotated tags: the message and the tagger address, and a ref name
new_repo tg
TAGBASE=$(head_of "$TMP/tg")
g "$TMP/tg" tag -a -m "release for $MAIL" t1
revs "$TMP/revfile" "$(head_of "$TMP/tg" t1)" "^$TAGBASE"
run "$TMP/tg" --range "$TMP/revfile" --ref refs/tags/t1 "$(head_of "$TMP/tg" t1)"
expect "--ref: an annotated tag's message is scanned" 1 "tag-message"
g "$TMP/tg" -c user.email="$BAD_ID" tag -a -m "clean" t2
run "$TMP/tg" --range "$TMP/revfile" --ref refs/tags/t2 "$(head_of "$TMP/tg" t2)"
expect "--ref: a corporate tagger address exits 1" 1 "tag-email"
g "$TMP/tg" tag -a -m "clean" t3
run "$TMP/tg" --range "$TMP/revfile" --ref refs/tags/t3 "$(head_of "$TMP/tg" t3)"
expect "--ref: a clean annotated tag passes (control)" 0
LEAK_PATTERNS_PRIVATE="$TMP/idpriv.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/tg" --range "$TMP/revfile" --ref "refs/heads/work-$PRIV_WORD" "$TAGBASE"
expect "--ref: a ref name is scanned with the private patterns" 1 "ref:private"
no_word "ref name hit"
unset LEAK_PATTERNS_PRIVATE

# --- 11g. private patterns are never printed: every print path -------------------
printf '(unclosed\n' > "$TMP/bad2.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/bad2.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/guard"
expect "an invalid private regex exits 2 and names its line, not its text" 2 "line 1"
case $OUT in *"(unclosed"*) bad "invalid private regex is printed: $OUT" ;; *) ok "the invalid private regex text is not printed" ;; esac
LEAK_PATTERNS_PRIVATE="$TMP/does-not-exist-$PRIV_WORD"
export LEAK_PATTERNS_PRIVATE
run "$TMP/guard"
expect "an unreadable private file exits 2 without printing its path" 2 "unreadable"
case $OUT in *"$PRIV_WORD"*) bad "the private path is printed: $OUT" ;; *) ok "the unreadable private path is not printed" ;; esac
printf '%s\n' "$PRIV_WORD" > "$TMP/pw.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/pw.patterns"
export LEAK_PATTERNS_PRIVATE
printf 'some corpus\n' > "$TMP/pw.corpus"
run "$TMP/guard" --canary "$TMP/pw.corpus"
expect "a dead-filter failure does not print the canary path" 2 "dead filter"
case $OUT in *"pw.corpus"*) bad "the canary path is printed: $OUT" ;; *) ok "the canary path is not printed" ;; esac
new_repo mal
printf 'abc\tmessage\t%s\treason %s\n' "$PRPAT" "$PRIV_WORD" > "$TMP/mal/tools/leak-history-accepted.txt"
run "$TMP/mal" --history
expect "a malformed accepted line exits 2 and names its line number, not its text" 2 "line 1"
no_word "malformed accepted line"
# control: "absent" can fail. A generic hit in the same kind of run still prints its pattern.
new_repo gen
printf 'k %s\n' "$MAIL" > "$TMP/gen/g.txt"
run "$TMP/gen"
expect "control: a generic hit still prints its pattern" 1 "$EMAILPAT"
unset LEAK_PATTERNS_PRIVATE

# --- 11g. other credential shapes reach every mode, not only the tree scan -----------------------------
new_repo cred
for c in "$CRED_KEY" "$CRED_PGP" "$CRED_ANT" "$CRED_AWS" "$CRED_SLACK" "$CRED_SLACK_APP"; do
    printf 'fix: do it\n\n%s\n' "$c" > "$TMP/cred.msg"
    run "$TMP/cred" --message "$TMP/cred.msg"
    expect "--message catches a credential shape" 1
done
(cd "$TMP/cred" && git commit -q --allow-empty -m "fix: do it" -m "$CRED_ANT")
run "$TMP/cred" --history
expect "--history catches a credential shape in a commit message" 1
new_repo cred_diff
printf '%s\n' "$CRED_AWS" > "$TMP/cred_diff/k.txt"
commit_all "$TMP/cred_diff" "chore: add"
run "$TMP/cred_diff" --history
expect "--history catches a credential shape added in a diff" 1

# --- 11f. the allowlist drops generic hits only; a blanket entry is refused --------------------------------
new_repo allow_priv
printf '%s\n' "$PRIV_WORD" > "$TMP/allow_priv.patterns"
printf 'x %s y\n' "$PRIV_WORD" > "$TMP/allow_priv/notes.md"
printf '%s\n' "$PRIV_WORD" >> "$TMP/allow_priv/tools/leak-allowlist.txt"
printf 'fix: do it\n\nx %s y\n' "$PRIV_WORD" > "$TMP/allow_priv.msg"
LEAK_PATTERNS_PRIVATE="$TMP/allow_priv.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/allow_priv"
expect "an allowlist entry matching a private word does not silence the tree scan" 1 "notes.md:private"
run "$TMP/allow_priv" --message "$TMP/allow_priv.msg"
expect "an allowlist entry matching a private word does not silence --message" 1
commit_all "$TMP/allow_priv" "chore: note"
run "$TMP/allow_priv" --history
expect "an allowlist entry matching a private word does not silence --history" 1
unset LEAK_PATTERNS_PRIVATE
new_repo allow_mail
printf 'k %s\n' "$MAIL" > "$TMP/allow_mail/m.txt"
printf '%s\n' "$MAIL" >> "$TMP/allow_mail/tools/leak-allowlist.txt"
run "$TMP/allow_mail"
expect "control: an allowlist entry still silences a generic hit it names" 0
for blanket in '.*' '.+' '.*@.*' 'gh[pousr]_.*' '/Users/.*' 'pull/.*' 'sk-ant-.*'; do
    new_repo allow_blanket
    printf '%s\n' "$blanket" >> "$TMP/allow_blanket/tools/leak-allowlist.txt"
    run "$TMP/allow_blanket"
    expect "a blanket allowlist entry is refused: $blanket" 2 "canary shape"
    rm -rf "$TMP/allow_blanket"
done

# --- 11h. T0: a trusted copy reads its own configuration -----------------------------
# The copy is run in a repo whose own allowlist holds the planted address: a script that read the repo's tools/ would drop every hit.
new_repo t0
printf 'k %s\n' "$MAIL" > "$TMP/t0/leak.txt"
mkdir -p "$TMP/trusted/tools"
cp "$HERE/leak-check.sh" "$HERE/leak-patterns.txt" "$HERE/leak-allowlist.txt" "$HERE/leak-history-accepted.txt" "$TMP/trusted/tools/"
printf '%s\n' "$MAIL" >> "$TMP/t0/tools/leak-allowlist.txt"
run "$TMP/t0"
expect "control: the repo's own copy is silenced by its own allowlist" 0
# runt <repo> [args...]: the pristine copy outside the repo, run in the repo (as the shim does)
runt() { r=$1; shift; OUT=$(cd "$r" && sh "$TMP/trusted/tools/leak-check.sh" "$@" 2>&1); RC=$?; }
runt "$TMP/t0"
expect "T0: a trusted copy elsewhere still reports the hit" 1 "leak.txt"
# the branch's own pattern files, when pushed, are scanned with the private set only; and the private file's own path is a hit
new_repo t0b
BASE=$(head_of "$TMP/t0b")
printf '%s\n' "$PRIV_WORD" > "$TMP/t0b.patterns"
printf '# note\nsomething %s\n' "$PRIV_WORD" >> "$TMP/t0b/tools/leak-history-accepted.txt"
g "$TMP/t0b" add -A
g "$TMP/t0b" commit -q -m "chore: accept"
revs "$TMP/revfile" "$(head_of "$TMP/t0b")" "^$BASE"
LEAK_PATTERNS_PRIVATE="$TMP/t0b.patterns"
export LEAK_PATTERNS_PRIVATE
runt "$TMP/t0b" --range "$TMP/revfile"
expect "--range: an added line in the branch's accepted file is scanned with the private set" 1 "leak-history-accepted.txt"
no_word "pattern-file hit"
unset LEAK_PATTERNS_PRIVATE
runt "$TMP/t0b" --range "$TMP/revfile"
expect "control: without the private patterns the same push is clean (generic patterns are not applied to those files)" 0
new_repo t0c
BASE=$(head_of "$TMP/t0c")
printf '%s\n' "$PRIV_WORD" > "$TMP/t0c/mine.patterns"
g "$TMP/t0c" add -f mine.patterns
g "$TMP/t0c" commit -q -m "chore: oops"
revs "$TMP/revfile" "$(head_of "$TMP/t0c")" "^$BASE"
LEAK_PATTERNS_PRIVATE="$TMP/t0c/mine.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/t0c" --range "$TMP/revfile"
expect "--range: committing the private pattern file itself is a hit, not an exclusion" 1 "private-pattern-file"
unset LEAK_PATTERNS_PRIVATE

# --- 11i. the pre-push check, driven by its stdin ----------------------------------------
# hook_repo <name>: a repo with a bare origin, a pushed trunk and fetched tracking refs.
hook_repo() {
    new_repo "$1"
    HR="$TMP/$1"
    cp "$HERE/prepush-check.sh" "$HR/tools/"
    g "$HR" add -A
    g "$HR" commit -q -m "chore: prepush check"
    git init -q --bare "$TMP/$1.git"
    g "$HR" remote add origin "$TMP/$1.git"
    g "$HR" push -q origin HEAD:refs/heads/trunk 2> /dev/null
    g "$HR" fetch -q origin
    HBASE=$(head_of "$HR")
}
# hk <repo> <remote> <url> <stdin text>: run the check; sets RC and OUT
hk() {
    OUT=$(cd "$1" && printf '%s' "$4" | sh tools/prepush-check.sh "$2" "$3" 2>&1)
    RC=$?
}
line() { printf '%s %s %s %s\n' "$1" "$2" "$3" "$4"; }
hook_repo hk1
URL="$TMP/hk1.git"
g "$HR" checkout -q -b f1
put "$HR" leak.txt "k $MAIL" "chore: leak"
LTIP=$(head_of "$HR")
hk "$HR" origin "$URL" "$(line refs/heads/f1 "$LTIP" refs/heads/f1 "$ZEROS")"
expect "pre-push: a new branch with a leak is refused, with the one-line message" 1 "push refused (git push --no-verify skips this check)"
case $OUT in *"leak.txt"*) ok "pre-push: the hit is located" ;; *) bad "pre-push: no location: $OUT" ;; esac
g "$HR" checkout -q -b f2 "$HBASE"
put "$HR" ok.txt clean "chore: clean"
CTIP=$(head_of "$HR")
hk "$HR" origin "$URL" "$(line refs/heads/f2 "$CTIP" refs/heads/f2 "$ZEROS")"
expect "pre-push: a clean new branch passes (control)" 0
# an update scans only the new commit: the remote tip holds an older leak
g "$HR" checkout -q -b old "$HBASE"
put "$HR" older.txt "k $MAIL" "chore: older leak"
OLDL=$(head_of "$HR")
g "$HR" push -q --no-verify origin "$OLDL:refs/heads/g1" 2> /dev/null
g "$HR" fetch -q origin
put "$HR" more.txt more "chore: more"
hk "$HR" origin "$URL" "$(line refs/heads/old "$(head_of "$HR")" refs/heads/g1 "$OLDL")"
expect "pre-push: an update scans only what it adds (an older leak on the remote tip is not rescanned)" 0
# a force push whose old tip is not in the local object store: a wider range, still catches a leak
g "$HR" checkout -q -b f4 "$HBASE"
put "$HR" leak4.txt "k $MAIL" "chore: leak four"
L4=$(head_of "$HR")
hk "$HR" origin "$URL" "$(line refs/heads/f4 "$L4" refs/heads/gone 1111111111111111111111111111111111111111)"
expect "pre-push: an unknown old tip falls back to a wider range and still catches the leak" 1 "leak4.txt"
# the pushed branch's own tracking ref is not trusted: a deleted and re-pushed branch
g "$HR" checkout -q -b f5 "$HBASE"
put "$HR" leak5.txt "k $MAIL" "chore: leak five"
L5=$(head_of "$HR")
g "$HR" push -q --no-verify origin "$L5:refs/heads/stale" 2> /dev/null
g "$HR" fetch -q origin
git -C "$TMP/hk1.git" branch -q -D stale
hk "$HR" origin "$URL" "$(line refs/heads/stale "$L5" refs/heads/stale "$ZEROS")"
expect "pre-push: a stale tracking ref of the same branch does not hide its commits" 1 "leak5.txt"
# two stdin lines: the leak is in the first only; and a delete plus a leaking update
hk "$HR" origin "$URL" "$(line refs/heads/f1 "$LTIP" refs/heads/f1 "$ZEROS")
$(line refs/heads/f2 "$CTIP" refs/heads/f2 "$ZEROS")"
expect "pre-push: a leak in the first of two refs refuses the push" 1 "leak.txt"
hk "$HR" origin "$URL" "$(line refs/heads/f2 "$CTIP" refs/heads/f2 "$ZEROS")
$(line refs/heads/f1 "$LTIP" refs/heads/f1 "$ZEROS")"
expect "pre-push: a leak in the last of two refs refuses the push" 1 "leak.txt"
hk "$HR" origin "$URL" "$(line "(delete)" "$ZEROS" refs/heads/old "$LTIP")
$(line refs/heads/f1 "$LTIP" refs/heads/f1 "$ZEROS")"
expect "pre-push: a delete next to a leaking update refuses the push" 1 "leak.txt"
hk "$HR" origin "$URL" "$(line "(delete)" "$ZEROS" refs/heads/old "$LTIP")"
expect "pre-push: a delete alone passes and calls nothing" 0
# every remote is scanned: a leak known only to a second remote's tracking refs is still scanned for origin
git init -q --bare "$TMP/hk1b.git"
g "$HR" remote add other "$TMP/hk1b.git"
g "$HR" push -q --no-verify other "$LTIP:refs/heads/x" 2> /dev/null
g "$HR" fetch -q other
hk "$HR" origin "$URL" "$(line refs/heads/f1 "$LTIP" refs/heads/f1 "$ZEROS")"
expect "pre-push: another remote's tracking refs do not hide a commit from this remote" 1 "leak.txt"
hk "$HR" other "$TMP/hk1b.git" "$(line refs/heads/f1 "$LTIP" refs/heads/f1b "$ZEROS")"
expect "pre-push: a second remote that already holds the commit is not rescanned (its tracking refs are the base)" 0
hk "$HR" "$URL" "$URL" "$(line refs/heads/f1 "$LTIP" refs/heads/f1 "$ZEROS")"
expect "pre-push: a push by URL uses no tracking ref: the whole history of the tip is scanned" 1 "leak.txt"
g "$HR" config remote.origin.pushurl "$TMP/hk1b.git"
hk "$HR" origin "$TMP/hk1b.git" "$(line refs/heads/f1 "$LTIP" refs/heads/f1c "$ZEROS")"
expect "pre-push: a push url that differs from the fetch url does not trust the tracking refs" 1 "leak.txt"
g "$HR" config --unset remote.origin.pushurl
# annotated tag with a leaking message, a ref name with a private word
g "$HR" checkout -q f2
g "$HR" tag -a -m "for $MAIL" tmsg
hk "$HR" origin "$URL" "$(line refs/tags/tmsg "$(head_of "$HR" tmsg)" refs/tags/tmsg "$ZEROS")"
expect "pre-push: an annotated tag's message is scanned" 1 "tag-message"
printf '%s\n' "$PRIV_WORD" > "$TMP/hkpriv.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/hkpriv.patterns"
export LEAK_PATTERNS_PRIVATE
hk "$HR" origin "$URL" "$(line refs/heads/f2 "$CTIP" "refs/heads/proj-$PRIV_WORD" "$ZEROS")"
expect "pre-push: a ref name holding a private word is refused, without the word" 1 "private"
no_word "ref name"
# the private patterns: unset warns, relative refuses, missing refuses, each in one line
unset LEAK_PATTERNS_PRIVATE
hk "$HR" origin "$URL" "$(line refs/heads/f2 "$CTIP" refs/heads/f2 "$ZEROS")"
expect "pre-push: LEAK_PATTERNS_PRIVATE unset warns and passes" 0 "private patterns not checked"
LEAK_PATTERNS_PRIVATE="relative.patterns"
export LEAK_PATTERNS_PRIVATE
hk "$HR" origin "$URL" "$(line refs/heads/f2 "$CTIP" refs/heads/f2 "$ZEROS")"
expect "pre-push: a relative LEAK_PATTERNS_PRIVATE is refused" 1 "not an absolute path"
LEAK_PATTERNS_PRIVATE="$TMP/does-not-exist"
hk "$HR" origin "$URL" "$(line refs/heads/f2 "$CTIP" refs/heads/f2 "$ZEROS")"
expect "pre-push: an unreadable private file fails closed, naming --no-verify" 1 "push refused (git push --no-verify skips this check)"
[ "$(printf '%s\n' "$OUT" | wc -l | tr -d ' ')" -eq 1 ] && ok "pre-push: the could-not-run path prints one line" || bad "pre-push: could-not-run output is not one line: $OUT"
unset LEAK_PATTERNS_PRIVATE

# --- 11j. the installer and the shim, with real pushes ---------------------------------------
# inst_repo <name>: hook_repo plus a fetched refs/remotes/origin/main that carries tools/.
inst_repo() {
    hook_repo "$1"
    cp "$HERE/install-prepush.sh" "$HR/tools/"
    g "$HR" add -A
    g "$HR" commit -q -m "chore: tools"
    g "$HR" push -q origin HEAD:refs/heads/main 2> /dev/null
    g "$HR" fetch -q origin
    HOOKFILE="$HR/.git/hooks/pre-push"
}
mkdir -p "$TMP/shimtmp"
TMPDIR="$TMP/shimtmp"
export TMPDIR
inst_repo ins
OUT=$(cd "$HR" && sh tools/install-prepush.sh 2>&1)
RC=$?
expect "installer: installs the shim" 0
[ -x "$HOOKFILE" ] && ok "installer: the shim is executable" || bad "installer: the shim is not executable"
OUT=$(cd "$HR" && sh tools/install-prepush.sh 2>&1)
RC=$?
expect "installer: refuses to overwrite an existing pre-push hook" 2 "already exists"
OUT=$(cd "$HR" && sh tools/install-prepush.sh --check 2>&1)
RC=$?
expect "installer --check: reports an installed shim" 0
g "$HR" config core.hooksPath somewhere
OUT=$(cd "$HR" && sh tools/install-prepush.sh --check 2>&1)
RC=$?
expect "installer --check: a core.hooksPath set later is reported" 1 "core.hooksPath"
g "$HR" config --unset core.hooksPath
# real pushes through the shim
g "$HR" checkout -q -b leaky "$HBASE"
put "$HR" leak.txt "k $MAIL" "chore: leak"
g "$HR" push -q origin leaky > "$TMP/push.out" 2>&1
PRC=$?
[ "$PRC" -ne 0 ] && ok "shim: a push with a planted leak is refused" || bad "shim: the leaking push went through"
[ -z "$(git -C "$TMP/ins.git" rev-parse -q --verify refs/heads/leaky)" ] && ok "shim: the remote ref was not created" || bad "shim: the remote got the ref"
g "$HR" push -q --no-verify origin leaky > /dev/null 2>&1
[ -n "$(git -C "$TMP/ins.git" rev-parse -q --verify refs/heads/leaky)" ] && ok "shim: --no-verify bypasses it (documented)" || bad "shim: --no-verify did not bypass"
g "$HR" checkout -q -b cleanb "$HBASE"
put "$HR" fine.txt fine "chore: fine"
g "$HR" push -q origin cleanb > /dev/null 2>&1
[ -n "$(git -C "$TMP/ins.git" rev-parse -q --verify refs/heads/cleanb)" ] && ok "shim: a clean push goes through (control)" || bad "shim: a clean push was refused"
# a branch with no tools/ at all is still checked
g "$HR" checkout -q --orphan bare
g "$HR" rm -rfq . 2> /dev/null
printf 'k %s\n' "$MAIL" > "$HR/x.txt"
g "$HR" add x.txt
g "$HR" commit -q -m "chore: bare"
g "$HR" push -q origin bare > /dev/null 2>&1
[ $? -ne 0 ] && ok "shim: a branch without tools/ is still checked" || bad "shim: a branch without tools/ pushed unchecked"
# a linked worktree runs it too
g "$HR" worktree add -q "$TMP/inswt" -b wtb "$HBASE" 2> /dev/null
put "$TMP/inswt" leak2.txt "k $MAIL" "chore: leak"
g "$TMP/inswt" push -q origin wtb > /dev/null 2>&1
[ $? -ne 0 ] && ok "shim: a push from a linked worktree is checked" || bad "shim: a linked worktree pushed unchecked"
# H1: a branch's own hooks and its own copy of the check do not run
g "$HR" checkout -q -b hostile "$HBASE"
mkdir -p "$HR/tools/githooks"
printf '#!/bin/sh\necho ran > "%s/marker"\n' "$TMP" > "$HR/tools/githooks/post-checkout"
chmod +x "$HR/tools/githooks/post-checkout"
printf '#!/bin/sh\necho ran > "%s/marker2"\ncat > /dev/null\nexit 0\n' "$TMP" > "$HR/tools/prepush-check.sh"
printf 'k %s\n' "$MAIL" > "$HR/leak3.txt"
g "$HR" add -A
g "$HR" commit -q -m "chore: hostile"
g "$HR" checkout -q cleanb
g "$HR" checkout -q hostile
g "$HR" push -q origin hostile > /dev/null 2>&1
[ $? -ne 0 ] && ok "H1: a branch that weakens its own check is still refused" || bad "H1: the hostile branch pushed"
[ ! -e "$TMP/marker" ] && [ ! -e "$TMP/marker2" ] && ok "H1: no hook or check from the branch ran" || bad "H1: the branch's own code ran"
# a local branch named origin/main does not replace the trusted ref
g "$HR" checkout -q -b origin/main hostile
g "$HR" push -q origin origin/main:refs/heads/decoy > /dev/null 2>&1
[ $? -ne 0 ] && ok "shim: a decoy local branch named origin/main is not trusted" || bad "shim: decoy branch used"
g "$HR" checkout -q cleanb
# no trusted copy: refused naming --no-verify
g "$HR" update-ref -d refs/remotes/origin/main
g "$HR" push -q origin cleanb:refs/heads/again > "$TMP/push.out" 2>&1
[ $? -ne 0 ] && ok "shim: with no origin/main the push is refused" || bad "shim: pushed without a trusted copy"
grep -q -e '--no-verify' "$TMP/push.out" && ok "shim: the refusal names --no-verify" || bad "shim: refusal text: $(cat "$TMP/push.out")"
g "$HR" fetch -q origin
# the temp directory is removed
[ -z "$(ls -A "$TMP/shimtmp")" ] && ok "shim: no temp dir is left behind" || bad "shim: left behind: $(ls "$TMP/shimtmp")"
# installer refusals
hook_repo ins2
OUT=$(cd "$HR" && cp "$HERE/install-prepush.sh" tools/ && sh tools/install-prepush.sh 2>&1)
RC=$?
expect "installer: refuses when origin/main does not carry the check (fetch first)" 2 "origin/main"
inst_repo ins3
g "$HR" config core.hooksPath somewhere
OUT=$(cd "$HR" && sh tools/install-prepush.sh 2>&1)
RC=$?
expect "installer: refuses when core.hooksPath is set" 2 "core.hooksPath"
[ ! -e "$HOOKFILE" ] && ok "installer: nothing was written after a refusal" || bad "installer: wrote a hook after refusing"

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
