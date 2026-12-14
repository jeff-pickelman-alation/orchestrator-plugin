"""What a reader would paste into a shell from Markdown, for the scans over skill text (`test_forge_text_commands`,
`test_prompting_shell_text`): one walk, so the scans read fences and continued commands the same way."""
import re

SPAN = re.compile(r"`([^`]+)`")
# A fenced line ending in one of these continues on the next line.
CONTINUED = ("\\", "&&")


def shell_candidates(text):
    """(line number, shown text, candidates) for each line of Markdown `text` outside a fence (its code spans are the
    candidates), and for each command inside one, its lines joined across a trailing `\\` or `&&` (the `\\` dropped),
    reported at its first line as its one candidate. Fence lines are skipped; a continued command a fence ends is
    dropped."""
    in_fence, pending = False, None  # pending: (first line number, text so far) of a continued command
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence, pending = not in_fence, None
            continue
        if not in_fence:
            yield number, line.strip(), SPAN.findall(line)
            continue
        part = line.strip()
        start, joined = pending if pending else (number, "")
        continued = part.endswith(CONTINUED)
        if part.endswith("\\"):
            part = part[:-1].rstrip()
        joined = (joined + " " + part).strip()
        if continued:
            pending = (start, joined)
            continue
        pending = None
        yield start, joined, [joined]
