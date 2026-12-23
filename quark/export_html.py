"""A conversation as one HTML file to share: it opens in any browser, phone included, with
nothing to install and nothing fetched from the internet (styles and images go inside, and
the page's own rules forbid scripts and outside resources). Keys, tokens and passwords are
hidden before anything is written (see ShareRedactor)."""

from __future__ import annotations

import html
import json
import re
import time

from . import __version__
from .commands import readable_command_output
from .secrets import ShareRedactor
from .session import Session, first_words

MAX_TOOL_OUTPUT = 20000  # characters of each tool result kept (they start folded)
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
MAX_IMAGE_BYTES = 4 * 1024 * 1024

# Even if some text slipped through unescaped, the browser runs no script and loads nothing:
# only the page's own styles and images written inside it.
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"

_FENCE = re.compile(r"^(`{3,}|~{3,})[ \t]*([^\n`]*)\n(.*?)(?:^\1[ \t]*$|\Z)", re.S | re.M)
_SAFE_LINK = re.compile(r"(?i)^(https?://|mailto:)")


# --- Markdown: the subset models write (headings, lists, quotes, tables, code), always escaped.

def _inline(text: str) -> str:
    """Escapes `text` and turns `code`, **bold**, *italic*, ~~struck~~ and [links](https://…)
    into HTML. Only http(s) and mailto links become links."""
    spans: list[str] = []

    def keep(fragment: str) -> str:
        spans.append(fragment)
        return f"\x00{len(spans) - 1}\x00"

    text = re.sub(r"(`+)(.+?)\1", lambda m: keep(f"<code>{html.escape(m.group(2).strip())}</code>"), text)

    def link(match: re.Match) -> str:
        label, url = match.group(1), match.group(2).strip()
        if not _SAFE_LINK.match(url):
            return match.group(0)
        return keep(f'<a href="{html.escape(url, quote=True)}" rel="noopener noreferrer nofollow">{html.escape(label)}</a>')

    text = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", link, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"__(?=\S)(.+?)(?<=\S)__", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", text)
    text = re.sub(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])", r"<em>\1</em>", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], text)


def _table(lines: list[str]) -> str | None:
    if len(lines) < 2 or not re.fullmatch(r"\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*", lines[1]):
        return None

    def cells(line: str) -> list[str]:
        return [c.strip() for c in line.strip().strip("|").split("|")]

    head = "".join(f"<th>{_inline(c)}</th>" for c in cells(lines[0]))
    body = "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells(line)) + "</tr>" for line in lines[2:])
    return f'<div class="table"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _list(lines: list[str]) -> str:
    ordered = bool(re.match(r"\s*\d+[.)]\s", lines[0]))
    items: list[str] = []
    for line in lines:
        match = re.match(r"\s*(?:[-*+]|\d+[.)])\s+(.*)", line)
        if match:
            items.append(match.group(1))
        elif items:
            items[-1] += "\n" + line.strip()
    tag = "ol" if ordered else "ul"
    rows = "".join(
        "<li>" + re.sub(r"^\[([ xX])\]\s*", lambda m: "☑ " if m.group(1) != " " else "☐ ", _inline(item)).replace("\n", "<br>") + "</li>"
        for item in items
    )
    return f"<{tag}>{rows}</{tag}>"


def _blocks(text: str) -> str:
    out: list[str] = []
    for block in re.split(r"\n\s*\n", text.strip("\n")):
        lines = block.split("\n")
        first = lines[0].lstrip()
        heading = re.match(r"(#{1,6})\s+(.*)", first)
        if heading and len(lines) == 1:
            level = min(6, len(heading.group(1)) + 2)  # the page's own headings come first
            out.append(f"<h{level}>{_inline(heading.group(2).rstrip('#').strip())}</h{level}>")
        elif all(re.match(r"\s*>", line) for line in lines):
            inner = "\n".join(re.sub(r"^\s*>\s?", "", line) for line in lines)
            out.append(f"<blockquote>{_blocks(inner)}</blockquote>")
        elif re.match(r"\s*(?:[-*+]|\d+[.)])\s+", lines[0]):
            out.append(_list(lines))
        elif re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", block):
            out.append("<hr>")
        elif "|" in lines[0] and (table := _table(lines)):
            out.append(table)
        else:
            out.append("<p>" + "<br>".join(_inline(line) for line in lines) + "</p>")
    return "\n".join(out)


def render_markdown(text: str) -> str:
    """Markdown as HTML, every character escaped: what the model wrote can't add markup."""
    parts: list[str] = []
    position = 0
    for match in _FENCE.finditer(text):
        parts.append(_blocks(text[position:match.start()]))
        language = match.group(2).strip().split()[0] if match.group(2).strip() else ""
        label = f'<span class="lang">{html.escape(language)}</span>' if language else ""
        parts.append(f"<pre>{label}<code>{html.escape(match.group(3).rstrip())}</code></pre>")
        position = match.end()
    parts.append(_blocks(text[position:]))
    return "\n".join(p for p in parts if p)


# --- The page.

def _arguments(call, hide) -> str:
    try:
        arguments = json.loads(call.arguments) if isinstance(call.arguments, str) else call.arguments
    except (TypeError, ValueError):
        arguments = call.arguments
    if isinstance(arguments, dict):
        if set(arguments) <= {"command", "path", "pattern", "url", "query"} and len(arguments) == 1:
            return hide(str(next(iter(arguments.values()))))
        return hide(json.dumps(arguments, indent=2, ensure_ascii=False))
    return hide(str(arguments))


def _image(image: dict) -> str:
    media = str(image.get("media_type", ""))
    data = str(image.get("data", ""))
    if media not in IMAGE_TYPES or not re.fullmatch(r"[A-Za-z0-9+/=\s]+", data) or len(data) * 3 // 4 > MAX_IMAGE_BYTES:
        return '<p class="note">(an image that is not included)</p>'
    return f'<img alt="Attached image" src="data:{media};base64,{data.strip()}">'


def export_html(session: Session, redactor: ShareRedactor | None = None) -> str:
    """The conversation as a page to share. `redactor` hides secrets (by default, those of
    this machine); after the call, `redactor.hidden` says how many it hid."""
    hide = redactor if redactor is not None else ShareRedactor.for_machine(getattr(session, "workspace", None))
    counted = getattr(hide, "hidden", 0)
    title = hide(first_words([m.to_dict() for m in session.messages]) or session.name)
    if isinstance(hide, ShareRedactor):
        hide.hidden = counted  # the title repeats the first message: count what's hidden once
    exported = time.strftime("%Y-%m-%d %H:%M")
    turns: list[str] = []
    calls: dict[str, tuple[str, str]] = {}
    tool_html: dict[str, str] = {}
    shown_messages = 0
    for message in session.messages:
        if message.role == "system":
            continue
        shown_messages += 1
        if message.role == "user":
            body = render_markdown(hide(readable_command_output(message.content).strip()))
            images = "".join(_image(i) for i in message.images)
            turns.append(f'<section class="msg you"><h2>You</h2>{body}{images}</section>')
        elif message.role == "assistant":
            pieces = []
            if message.content.strip():
                pieces.append(render_markdown(hide(message.content.strip())))
            for call in message.tool_calls:
                calls[call.id] = (call.name, _arguments(call, hide))
                placeholder = f"\x01tool:{call.id}\x01"
                tool_html[call.id] = ""
                pieces.append(placeholder)
            if pieces:
                turns.append('<section class="msg quark"><h2>Quark</h2>' + "\n".join(pieces) + "</section>")
        elif message.role == "tool":
            output = hide(message.content or "")
            cut = len(output) > MAX_TOOL_OUTPUT
            if cut:
                output = output[:MAX_TOOL_OUTPUT]
            name, arguments = calls.get(message.tool_call_id or "", (message.name or "tool", ""))
            summary = html.escape(name) + (f' <code>{html.escape(arguments.splitlines()[0][:120])}</code>' if arguments else "")
            details = (
                f'<details class="tool"><summary>{summary}</summary>'
                + (f'<pre class="args"><code>{html.escape(arguments)}</code></pre>' if "\n" in arguments or len(arguments) > 120 else "")
                + f"<pre><code>{html.escape(output.rstrip()) or '(no output)'}</code></pre>"
                + ('<p class="note">Result cut.</p>' if cut else "")
                + "</details>"
            )
            if message.tool_call_id in tool_html:
                tool_html[message.tool_call_id] = details
            else:
                turns.append(f'<section class="msg quark">{details}</section>')
    for call_id, (name, arguments) in calls.items():
        if not tool_html.get(call_id):  # a call that never got its result
            tool_html[call_id] = (
                f'<details class="tool"><summary>{html.escape(name)}</summary>'
                f'<pre class="args"><code>{html.escape(arguments)}</code></pre><p class="note">No result.</p></details>'
            )
    body = re.sub(r"\x01tool:(.*?)\x01", lambda m: tool_html.get(m.group(1), ""), "\n".join(turns))
    hidden = hide.hidden if isinstance(hide, ShareRedactor) else 0
    notice = (
        f"{hidden} key(s), token(s) or private address(es) were hidden." if hidden else "No keys or tokens were found to hide."
    )
    return _PAGE.format(
        csp=CSP,
        title=html.escape(title),
        name=html.escape(hide(session.name)),
        exported=exported,
        count=shown_messages,
        body=body,
        notice=notice,
        version=__version__,
    )


_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="generator" content="Quark {version}">
<title>{title} · Quark</title>
<style>
:root {{ color-scheme: light dark; --bg:#fbfaf7; --fg:#1d1d1f; --muted:#6b6b70; --line:#e3e1db; --you:#eef3fb; --card:#ffffff; --code:#f3f1ec; --accent:#5b4bd6; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#16161a; --fg:#ececf1; --muted:#9a9aa3; --line:#2d2d34; --you:#1f2533; --card:#1c1c21; --code:#232329; --accent:#a99bff; }} }}
* {{ box-sizing: border-box; }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:16px/1.6 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }}
main {{ max-width:820px; margin:0 auto; padding:24px 16px 48px; }}
header {{ border-bottom:1px solid var(--line); margin-bottom:20px; padding-bottom:12px; }}
header h1 {{ font-size:1.4rem; line-height:1.3; margin:0 0 4px; overflow-wrap:anywhere; }}
.meta, .note, footer {{ color:var(--muted); font-size:.85rem; }}
.msg {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:4px 16px 8px; margin:0 0 14px; overflow-wrap:anywhere; }}
.msg.you {{ background:var(--you); }}
.msg h2 {{ font-size:.8rem; letter-spacing:.04em; text-transform:uppercase; color:var(--muted); margin:10px 0 2px; }}
.msg h3, .msg h4, .msg h5, .msg h6 {{ margin:14px 0 4px; line-height:1.3; }}
a {{ color:var(--accent); }}
code {{ font:.88em/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; background:var(--code); border-radius:4px; padding:1px 4px; }}
pre {{ background:var(--code); border-radius:8px; padding:10px 12px; overflow-x:auto; position:relative; }}
pre code {{ background:none; padding:0; white-space:pre; }}
pre .lang {{ position:absolute; top:4px; right:8px; font-size:.7rem; color:var(--muted); }}
blockquote {{ border-left:3px solid var(--line); margin:8px 0; padding:0 12px; color:var(--muted); }}
img {{ max-width:100%; border-radius:8px; margin:6px 0; }}
.table {{ overflow-x:auto; }}
table {{ border-collapse:collapse; margin:8px 0; }}
th, td {{ border:1px solid var(--line); padding:4px 8px; text-align:left; vertical-align:top; }}
details.tool {{ border:1px solid var(--line); border-radius:8px; margin:8px 0; padding:4px 10px; }}
details.tool summary {{ cursor:pointer; font-size:.9rem; color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
details.tool[open] summary {{ white-space:normal; }}
footer {{ border-top:1px solid var(--line); margin-top:24px; padding-top:10px; }}
@media print {{ details.tool {{ display:none; }} .msg {{ break-inside:avoid; }} }}
</style>
</head>
<body>
<main>
<header>
<h1>{title}</h1>
<div class="meta">Quark conversation <code>{name}</code> · {count} message(s) · exported {exported}</div>
</header>
{body}
<footer>{notice} Review it before you share it. Made with Quark {version}; opens in any browser, offline.</footer>
</main>
</body>
</html>
"""
