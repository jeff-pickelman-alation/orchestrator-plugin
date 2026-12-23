#!/bin/sh
# Start a hook's python only in the sessions it acts in. One rule, here and nowhere else (the python hooks do not
# re-check it): usage `gate.sh <mode> <script.py>`.
#   marked  run when this session is marked      (<data dir>/active/<session id> exists)
#   seam    run when marked, or when the option seam_all_sessions is true
#   state   run when marked, or when the session is watched (<data dir>/watch/<session id>/ exists)
#   block   no script: the PreCompact hold. Exit 2 (Claude Code then skips the auto-compaction) when this session is
#           marked, or is a self re-seat's predecessor whose hold record (<data dir>/held/<session id>, written by its
#           successor's orch-boot as it unmarks it) is under 60 minutes old; and its soft seam notice has fired
#           (<data dir>/seam/<session id>.soft exists), the option autocompact_hold is not false, and the compaction
#           is not a subagent's (its stdin names a string agent_id). The 60 minutes keep the predecessor's closing
#           reply out of a summary and equal the hand-over window in which its successor closes its terminal
#           (orchestrator-paradev screens.HANDOVER_MAX_AGE); after them the pane is a plain session's. The seam
#           notice words its hold from activation.HOLD_MINUTES; tests/test_hook_gate.py holds the three equal. Only a
#           regular file counts, aged by its own mtime through find; a find that is missing or fails prints nothing,
#           so it never holds. No other mode reads held/. It never starts python: it runs before every model call
#           once past the compaction threshold.
#   title   run when the prompt on stdin carries the session-title marker (`orch-session-title=`), in any session: the
#           session it titles is not marked yet. It runs on every prompt, so it never starts python without the marker, and
#           it exits 0 when the script is unreadable or python3 is not on the PATH.
#   kill    the kill guard (PreToolUse, Bash): run only when this session is marked AND the call's text holds `kill` or
#           `pgrep` (stdin is read here and handed to the script, so a call without those words starts no python). Never
#           on a guess: with the data dir or the id unreadable, or the session unmarked, it exits 0, so the owner's own
#           sessions are untouched. The script's exit status 2 (the refusal) is this script's; any other status of it, and a
#           missing script, is 0. It pipes the text into python instead of `exec`, so python's parent is this `sh`.
#   banner  run when `orch-boot` has armed this session's startup banner (<data dir>/banner/<session id> exists). It
#           runs after every Bash call, so it never starts python without the flag.
# The data dir is $CLAUDE_PLUGIN_DATA and the session id $CLAUDE_CODE_SESSION_ID, both in every hook's environment.
# When either is missing, or the id is not one the markers can name, the script runs: a plain session then gets the
# behaviour it had before the gate; block never holds on a guess and banner has no flag to show, so both exit 0. An
# unknown mode exits 0. `exec` keeps python's parent the Claude process (every mode but `kill`, which pipes).

mode=$1
script=$2
d=$CLAUDE_PLUGIN_DATA
s=$CLAUDE_CODE_SESSION_ID

# opt_is <value> <want>: the value, whitespace-trimmed, equals true or false in any letter case. Mirrors config._bool
# on ASCII values; python's str.strip also trims a few non-ASCII characters this does not.
opt_is() {
    v=$1
    v=${v#"${v%%[![:space:]]*}"}
    v=${v%"${v##*[![:space:]]}"}
    case $2 in
        true) case $v in [Tt][Rr][Uu][Ee]) return 0 ;; esac ;;
        false) case $v in [Ff][Aa][Ll][Ss][Ee]) return 0 ;; esac ;;
    esac
    return 1
}

run() {
    exec python3 "$script"
}

# named: the data dir and session id are set and the id is one a marker can name.
named() {
    [ -n "$d" ] && [ -n "$s" ] || return 1
    case $s in *[!A-Za-z0-9-]*) return 1 ;; esac
    [ "${#s}" -le 64 ]
}

case $mode in
    marked | seam | state | block | banner | kill | title) ;;
    *) exit 0 ;;
esac

if [ "$mode" = banner ]; then
    named && [ -e "$d/banner/$s" ] && run
    exit 0
fi

if [ "$mode" = title ]; then
    # A missing script or no python3 would make `exec` exit 2 or 127: exit 0 instead, before the prompt is read.
    [ -r "$script" ] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    input=$(cat)
    case $input in *orch-session-title=*) exec python3 "$script" <<EOF
$input
EOF
    ;; esac
    exit 0
fi

if [ "$mode" = kill ]; then
    named && [ -e "$d/active/$s" ] || exit 0
    input=$(cat)
    case $input in *kill* | *pgrep*) ;; *) exit 0 ;; esac
    # Python's own failures (a missing script is its exit 2, the refusal's status) never block: only the script's own 2 does.
    [ -f "$script" ] && [ -r "$script" ] || exit 0
    printf '%s' "$input" | python3 "$script"
    [ $? -eq 2 ] && exit 2
    exit 0
fi

if [ "$mode" = block ]; then
    named || exit 0
    [ -e "$d/seam/$s.soft" ] || exit 0
    if [ ! -e "$d/active/$s" ]; then
        [ -e "$d/held/$s" ] || exit 0
        # find prints the path only for a regular file under 60 minutes old (find's exit status says nothing of that).
        [ -n "$(find "$d/held/$s" -prune -type f -mmin -60 2>/dev/null)" ] || exit 0
    fi
    opt_is "$CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD" false && exit 0
    # A subagent's compaction carries the parent's session id and a string agent_id; a main session's has no such key.
    input=$(cat)
    printf '%s' "$input" | grep -q -E '"agent_id"[[:space:]]*:[[:space:]]*"' && exit 0
    echo "orchestrator plugin: auto-compaction is held off in this session (option autocompact_hold)" >&2
    exit 2
fi

named || run

[ -e "$d/active/$s" ] && run
case $mode in
    seam) opt_is "$CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS" true && run ;;
    state) [ -d "$d/watch/$s" ] && run ;;
esac
exit 0
