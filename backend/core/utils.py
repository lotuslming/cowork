from __future__ import annotations

import markdown as md
import bleach


# Keep this conservative; expand as needed.
_ALLOWED_TAGS = [
    "a",
    "b",
    "blockquote",
    "br",
    "code",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "span",
    "strong",
    "ul",
]
_ALLOWED_ATTRS = {
    "a": ["href", "title", "target", "rel"],
    "img": ["src", "alt", "title"],
    "span": ["class"],
    "code": ["class"],
    "pre": ["class"],
}


def render_card_html(markdown_text: str) -> str:
    """
    Convert Markdown to HTML and sanitize it to prevent XSS.

    Note: In production you may also want to restrict/transform <img src=...> and links.
    """
    if not markdown_text:
        return ""

    raw_html = md.markdown(
        markdown_text,
        extensions=["extra", "tables", "fenced_code", "sane_lists"],
        output_format="html5",
    )
    cleaned = bleach.clean(raw_html, tags=_ALLOWED_TAGS, attributes=_ALLOWED_ATTRS, strip=True)
    return cleaned

