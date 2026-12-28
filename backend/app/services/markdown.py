"""Renders the Markdown subset of the frontend's lib/markdown.ts in email: bold, italic, underline,
links, flat lists, and a line break for every newline. Everything else, HTML included, is text."""

import re
from html import escape

# In order: an escaped character, a link, a bare URL (which can hold underscores), a delimiter run.
_TOKEN = re.compile(
    r"\\(?P<escaped>[!-/:-@\[-`{-~])"
    r"|\[(?P<text>(?:\\.|[^\[\]\\\n])+)\]\((?P<href>(?:https?:|mailto:)[^\s()]+)\)"
    r"|(?P<url>https?://[^\s<>]*[^\s<>*_.,;:!?'\")])"
    r"|(?P<run>\*+|_+)",
    re.IGNORECASE,
)
_ITEM = re.compile(r"(?:(?P<bullet>-)|(?P<number>\d{1,9})\.)(?: (?P<body>.*))?")
_TAGS = {"**": "b", "__": "u", "*": "i", "_": "i"}


def _inline(source: str, link_style: str | None) -> str:
    """HTML, or plain text when `link_style` is None."""
    html = link_style is not None
    parts: list[str] = []
    # Open delimiters, and where each is in `parts`. One that never closes stays as typed.
    stack: list[tuple[str, int]] = []

    def text(value: str) -> str:
        return escape(value) if html else value

    def link(href: str, label: str) -> str:
        return f'<a href="{escape(href)}" style="{link_style}">{label}</a>'

    def delimiters(run: str, before: str, after: str) -> None:
        can_open = bool(after.strip())
        can_close = bool(before.strip())
        if run == "_":
            can_open = can_open and not before.isalnum()
            can_close = can_close and not after.isalnum()
        left = len(run)
        while left:
            if can_close and stack and stack[-1][0][0] == run[0] and len(stack[-1][0]) <= left:
                mark, start = stack.pop()
                parts[start] = f"<{_TAGS[mark]}>" if html else ""
                parts.append(f"</{_TAGS[mark]}>" if html else "")
                left -= len(mark)
            elif can_open:
                mark = run[0] * min(left, 2)
                stack.append((mark, len(parts)))
                parts.append(mark)
                left -= len(mark)
            else:
                parts.append(run[0] * left)
                left = 0

    end = 0
    for match in _TOKEN.finditer(source):
        parts.append(text(source[end : match.start()]))
        end = match.end()
        if match["escaped"]:
            parts.append(text(match["escaped"]))
        elif match["text"]:
            label, href = _inline(match["text"], link_style), match["href"]
            parts.append(link(href, label) if html else f"{label} ({href.removeprefix('mailto:')})")
        elif match["url"]:
            parts.append(link(match["url"], text(match["url"])) if html else match["url"])
        else:
            delimiters(match["run"], source[: match.start()][-1:], source[end : end + 1])
    parts.append(text(source[end:]))
    return "".join(parts)


def markdown_to_text(markdown: str) -> str:
    lines = []
    for line in markdown.splitlines():
        item = _ITEM.fullmatch(line)
        marker = f"{item['bullet'] or item['number'] + '.'} " if item else ""
        lines.append(marker + _inline((item["body"] or "") if item else line, None))
    return "\n".join(lines)


def markdown_to_html(markdown: str, link_style: str) -> str:
    """Safe to put in a page: text is escaped, and links are only http, https, or mailto."""
    out: list[str] = []
    open_list: str | None = None
    for line in markdown.splitlines():
        item = _ITEM.fullmatch(line)
        kind = ("ul" if item["bullet"] else "ol") if item else None
        if open_list and kind != open_list:
            out.append(f"</{open_list}>")
        if item and kind != open_list:
            start = f' start="{int(item["number"])}"' if item["number"] else ""
            out.append(f'<{kind}{start} style="margin:0;padding-left:1.5em;">')
        open_list = kind
        if item:
            out.append(f"<li>{_inline(item['body'] or '', link_style)}</li>")
        else:
            out.append(f"<div>{_inline(line, link_style) or '<br>'}</div>")
    if open_list:
        out.append(f"</{open_list}>")
    return "".join(out)
