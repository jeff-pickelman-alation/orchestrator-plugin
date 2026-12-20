"""The policy's `reseat-self` grant: the one-line hint the soft context-seam notice carries when a person could skip
the `/clear`, and the human path's refusal when the grant is there (`reseating_prev_terminal`)."""
from . import address, config, pluginskills

# The adapter skill that launches a fresh orchestrator session; its plugin being installed at user scope is what
# "a backend preset that launches sessions is installed" means here.
RESEAT_SKILL = ("orchestrator-paradev", "orchestrator-reseat")
HINT = ("If you are the orchestrator and the person never chose, tell them, in one line, that `reseat-self: yes` "
        "in the personal policy lets you re-seat yourself without a /clear (`orchestrator-setup` writes it).")


def reseat_self_hint(env):
    """HINT when a session-launching backend preset is installed and the policy has no `reseat-self` line (an answer
    of either value is a choice and silences it); else None. A lookup that cannot answer returns None."""
    try:
        if RESEAT_SKILL not in pluginskills.installed_skills(env):
            return None
        return None if _policy_reseat_self(env) is not None else HINT
    except Exception:  # the seam notice never fails over a hint
        return None


def _policy_reseat_self(env):
    """The policy's `reseat-self` value, or None when the line is absent or the policy cannot be read."""
    try:
        with open(config.policy_path(env), encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    return config.policy_values(text, ("reseat-self",)).get("reseat-self")


def reseat_self_granted(env):
    """True when the policy's `reseat-self` value starts with the word `yes` and the session-launching preset's
    re-seat skill is installed: the orchestrator re-seats itself and never asks for a `/clear`. False otherwise, and
    when either lookup cannot answer (an address write never fails on a broken lookup)."""
    try:
        value = _policy_reseat_self(env)
        if not value or value.split(None, 1)[0].strip(",.;:").lower() != "yes":
            return False
        return RESEAT_SKILL in pluginskills.installed_skills(env)
    except Exception:  # an unreadable install list is no grant: the write goes ahead as before
        return False


HUMAN_PATH = ("the policy grants reseat-self and orchestrator-reseat is installed: you re-seat yourself with "
              "orch-reseat (it writes reseating after its gate), and nobody is asked to /clear you. "
              "Pass --human-clear only on your partner's word that they will clear this session")


def reseating_prev_terminal(env, current, prev_terminal, launching, human_clear):
    """The `prev_terminal` a `reseating` set writes: the one given, else the session's own backend terminal (the
    human path then records it, as orch-reseat does). Raises address.Refused (cause `reseat-self`) for the human path
    taken by mistake: a set that passes none of `--launching`, `--prev-terminal` (an orch-reseat of any version passes
    it) and `--human-clear` while the grant holds. `current` is the address as read (for the message only): when it
    already carries a launch, a command's successor may be booting, so the message never offers `--human-clear`."""
    if not (launching or prev_terminal or human_clear) and reseat_self_granted(env):
        if current and current.get("state") == "reseating" and current.get("launch"):
            raise address.Refused("this reseating carries a launch from orch-reseat: a successor may be booting. "
                                  "Act on nothing and tell your partner", cause="reseat-self")
        raise address.Refused(HUMAN_PATH, cause="reseat-self")
    return prev_terminal or config.backend_terminal(env)
