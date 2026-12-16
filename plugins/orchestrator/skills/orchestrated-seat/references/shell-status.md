# Exit statuses above 128, and pkill -f

The shell detail behind one `orchestrated-seat` § Evidence rules bullet; reached from there for an exit status above
128, or before `pkill -f`.

## Exit statuses above 128

An exit status of 128 + N means signal N ended the process: SIGTERM (15) gives 143 and SIGINT (2) gives 130. When you
killed a run of your own, its 143 is your kill: report it as that, not as a failure. The probe:
`sh -c 'sleep 30 & kill $!; wait $!; echo $?'` prints 143 on macOS and Linux.

## Before pkill -f

A `pkill -f` whose pattern also matches your own shell's command line kills that shell on Linux, while macOS's `pkill`
skips its caller's ancestors, so a pattern that is safe on macOS can end your own shell on Linux. Match on something
only the target carries, and read the lane's probe afterwards. A command line other sessions share (a unit suite's)
carries nothing unique: stop only a process you started, by its pid or task id.
