"""An environment isolated from the machine running the tests: a temp `HOME` and `CLAUDE_CONFIG_DIR`, and no backend
terminal id or launch nonce. A command under test reads the personal policy, the installed skills and its own
terminal from these, so a test that inherits the developer's would pass or fail by what that machine has set."""
import os
from unittest import mock

# Read by the commands under test from the environment; a value inherited from the shell that runs the suite would
# stand in for the one a test means to give (or to leave unset).
SCRUBBED = ("SUPERSET_TERMINAL_ID", "PARADEV_TERMINAL_ID", "ORCH_LAUNCH_NONCE", "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_PLUGIN_DATA")


def isolate(case, tmp):
    """Patch `os.environ` for the life of `case` (undone at its cleanup): `HOME` and `CLAUDE_CONFIG_DIR` under `tmp`,
    and every `SCRUBBED` variable removed. Every subprocess the test starts without its own `env` inherits it."""
    home = os.path.join(tmp, "home")
    config = os.path.join(tmp, "cfg")
    os.makedirs(home, exist_ok=True)
    os.makedirs(config, exist_ok=True)
    patcher = mock.patch.dict(os.environ, {"HOME": home, "CLAUDE_CONFIG_DIR": config})
    patcher.start()
    case.addCleanup(patcher.stop)
    for key in SCRUBBED:
        os.environ.pop(key, None)
    return config
