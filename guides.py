"""
/guide: Claude researches a Destiny 2 activity on the web and writes a how-to,
which is rendered as a PDF.

Only main content: raids, dungeons, exotic missions, campaign missions and questlines.
"""

import io
import re
from datetime import datetime, timezone

import markdown
from fpdf import FPDF
from fpdf.fonts import FontFace

MAX_SEARCHES = 8
GUIDE_MAX_TOKENS = 12000

GUIDE_SYSTEM = """You write clear, accurate Destiny 2 how-to guides that a fireteam can follow.

Scope: ONLY main content: raids, dungeons, exotic missions, campaign missions, and questlines/quests.
If the request is anything else (farming, grinding, builds, god rolls, PvP, general tips), reply with
exactly one line: REFUSE: <short reason>. Do the same if it isn't a real Destiny 2 activity.

Research first: use web search several times to check the CURRENT mechanics (Bungie changes things,
and your own memory may be out of date). Prefer recent guides and note when sources disagree.

Then output ONLY the guide in Markdown, with no preamble, in this shape:
# <Activity name>
One short paragraph: what it is, where to launch it, and how long it takes.
## Before You Go
Power/difficulty notes, recommended subclasses, weapons, champions/surges if relevant.
## <Encounter or step name>   (one section per encounter, boss, or quest step, in order)
### Mechanics
Numbered steps, in the order the fireteam does them.
### Roles
Who does what (for a fireteam of the right size).
### Common Wipes
Bullets.
## Rewards
## Sources
A bullet list of the URLs you used.

Formatting rules: use '-' bullets, '1.' numbered steps, and lines starting with '> Tip:' for tips.
Bold key names with **. No tables, images, emojis, or HTML."""


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "guide"


async def write_guide(claude, activity: str, model: str, record_usage) -> tuple[bool, str]:
    """-> (ok, markdown) or (False, reason)."""
    messages = [{"role": "user", "content": f"Write the guide for: {activity}"}]
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_SEARCHES}]
    text_parts = []
    for _ in range(4):  # long research can come back as pause_turn; keep going
        resp = await claude.messages.create(model=model, max_tokens=GUIDE_MAX_TOKENS,
                                            system=GUIDE_SYSTEM, messages=messages, tools=tools)
        record_usage(model, resp)
        text_parts += [b.text for b in resp.content if b.type == "text"]
        if resp.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant",
                                "content": [b.model_dump(exclude_none=True) for b in resp.content]}]
    text = "\n".join(text_parts).strip()

    if "REFUSE:" in text[:300] and "# " not in text[:300]:
        return False, text.split("REFUSE:", 1)[1].strip().splitlines()[0]
    start = re.search(r"^# ", text, re.MULTILINE)  # drop any "let me search..." chatter
    if not start:
        return False, "Claude didn't come back with a guide. Try again."
    return True, text[start.start():]


# ---------- PDF ----------

# The built-in PDF fonts only cover Latin-1, so swap fancy punctuation for plain versions
_REPLACE = {"\u2014": "-", "\u2013": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
            "\u2026": "...", "\u2022": "-", "\u2192": "->", "\u2190": "<-", "\u00a0": " ", "\u2212": "-",
            "\u00d7": "x", "\u2264": "<=", "\u2265": ">="}


def _latin1(s: str) -> str:
    for a, b in _REPLACE.items():
        s = s.replace(a, b)
    return s.encode("latin-1", "ignore").decode("latin-1")


ACCENT = (227, 140, 44)   # Destiny-ish orange
DARK = (30, 34, 44)
MUTED = (110, 116, 130)


class GuidePDF(FPDF):
    def __init__(self, title: str):
        super().__init__(format="Letter")
        self.guide_title = title
        self.set_margins(18, 18, 18)
        self.set_auto_page_break(True, margin=18)

    def header(self):
        if self.page_no() == 1:
            return
        self.set_font("Helvetica", "B", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 6, _latin1(self.guide_title.upper()), align="L")
        self.ln(8)

    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 6, f"Destiny 2 Guide  |  Page {self.page_no()}", align="C")


def render_pdf(md_text: str, model_label: str) -> bytes:
    lines = md_text.strip().splitlines()
    title = lines[0].lstrip("# ").strip() if lines else "Guide"
    body = "\n".join(lines[1:])

    # Tips: "> Tip: ..." -> a blockquote with a bold label
    body = re.sub(r"^>\s*Tip:\s*", "> **Tip:** ", body, flags=re.MULTILINE)
    html = markdown.markdown(_latin1(body), extensions=["sane_lists"])
    html = re.sub(r"<blockquote>\s*<p>", "<blockquote><p>", html)

    pdf = GuidePDF(title)
    pdf.add_page()

    # Title banner
    pdf.set_fill_color(*DARK)
    pdf.rect(0, 0, pdf.w, 42, style="F")
    pdf.set_fill_color(*ACCENT)
    pdf.rect(0, 42, pdf.w, 1.6, style="F")
    pdf.set_xy(18, 12)
    pdf.set_text_color(*ACCENT)
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(0, 5, "DESTINY 2  |  HOW-TO GUIDE")
    pdf.set_xy(18, 19)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 22)
    pdf.multi_cell(0, 10, _latin1(title))
    pdf.set_xy(18, 48)
    pdf.set_text_color(*MUTED)
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(0, 5, f"Researched and written by Claude ({model_label}) on "
                   f"{datetime.now(timezone.utc):%B %d, %Y}. Double-check anything that seems off.")
    pdf.ln(10)

    pdf.set_text_color(*DARK)
    pdf.set_font("Helvetica", "", 10.5)
    pdf.write_html(
        html,
        tag_styles={
            "h2": FontFace(color=ACCENT, size_pt=15, emphasis="BOLD"),
            "h3": FontFace(color=DARK, size_pt=11.5, emphasis="BOLD"),
            "blockquote": FontFace(color=(70, 90, 120), emphasis="ITALICS"),
            "a": FontFace(color=(40, 100, 180)),
        },
        li_prefix_color=ACCENT,
    )
    out = io.BytesIO()
    pdf.output(out)
    return out.getvalue()
