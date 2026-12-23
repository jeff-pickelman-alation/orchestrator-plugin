# Exit statuses above 128, and pkill

The shell detail behind one `orchestrated-seat` § Evidence rules bullet; reached from there for an exit status above
128, or before a pkill.

## Exit statuses above 128

An exit status of 128 + N means signal N ended the process: SIGTERM (15) gives 143 and SIGINT (2) gives 130. When you
killed a run of your own, its 143 is your kill: report it as that, not as a failure. The probe:
`sh -c 'sleep 30 & kill $!; wait $!; echo $?'` prints 143 on macOS and Linux.

## Before pkill -f

In an orchestrator or seat session the plugin's kill guard refuses a plain `pkill` or `killall`, whatever the pattern:
stop a process you started by the pid you recorded when you started it (`$!`, or a pid file), and a background task by its
task id. A broad kill is the human's, typed with `!`. The reason it is broad: a `pkill -f` pattern that also matches your
own shell's command line kills that shell on Linux, while macOS's `pkill` skips its caller's ancestors, and a command line
other sessions share (a unit suite's) carries nothing unique, so a pattern can end other sessions' runs.
