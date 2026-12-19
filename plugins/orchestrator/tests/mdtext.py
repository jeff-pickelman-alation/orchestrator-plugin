"""Reading skill text for the tests that pin a rule to the section that carries it (`test_seat_references`,
`test_untrusted_text_rules`): one `section`, so two tests over the same skill read the same body for one heading."""
import re


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def section(text, heading):
    """The text under the heading `<heading>` (any level) up to the next heading of the same or higher level, with its
    whitespace collapsed; "" when the heading is absent."""
    lines, out, level = text.splitlines(), [], None
    for line in lines:
        match = re.match(r"(#{1,6})\s+(.*\S)", line)
        if level is None:
            if match and match.group(2) == heading:
                level = len(match.group(1))
        elif match and len(match.group(1)) <= level:
            break
        elif level is not None:
            out.append(line)
    return " ".join(" ".join(out).split())  # one line: a rule wrapped across lines still reads as itself


def numbered_item(text, number):
    """Item `<number>.` of a numbered list whose items open as `<number>. **` in collapsed `text`, up to the next
    item's opening; "" when the item is absent."""
    match = re.search(r"(?<!\d)%d\. \*\*(.*?)(?=(?<!\d)%d\. \*\*|\Z)" % (number, number + 1), text, re.S)
    return match.group(0) if match else ""
