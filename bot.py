"""
Claude Discord bot
- Talk to it naturally: say "claude ...", @mention it, or reply to one of its messages.
  Other messages get a quick, cheap check to see if they're aimed at the bot.
- c!ask / /ask always get an answer
- Remembers the last few messages per channel so it can follow a conversation
- /reset clears that channel's memory
"""

import asyncio
import base64
import io
import json
import os
import random
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiohttp
import discord
from PIL import Image
from discord import app_commands
from discord.ext import commands
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

load_dotenv()  # before importing destiny, which reads BUNGIE_API_KEY
import destiny  # noqa: E402
import guides  # noqa: E402

load_dotenv()

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1024"))
CHAT_TIMEZONE = ZoneInfo(os.getenv("CHAT_TIMEZONE", "America/New_York"))  # for chat timestamps

# --- Model choice for /ask and c!ask (only for that one question; never carries over) ---
MODELS = {
    "haiku": os.getenv("HAIKU_MODEL", "claude-haiku-5-5"),
    "sonnet": os.getenv("SONNET_MODEL", "claude-sonnet-5-5"),
    "opus": os.getenv("OPUS_MODEL", "claude-opus-5-5"),
}
OPUS_DAILY_CAP = int(os.getenv("OPUS_DAILY_CAP", "50"))  # Opus asks per day (UTC), whole server
OPUS_MAX_TOKENS = int(os.getenv("OPUS_MAX_TOKENS", "4096"))  # Opus gets room for longer answers
MAX_TOOL_ROUNDS = 3  # Bungie lookups Claude can chain for one answer

# --- Web search: only when someone explicitly asks for it ---
SEARCH_REQUEST = re.compile(
    r"\b(?:search|google|googling|bing|look\s+(?:it|that|this|them)?\s*up|lookup|look\s+online|"
    r"check\s+online|find\s+online|online\s+search|internet|on\s+the\s+web|web\s*search)\b",
    re.IGNORECASE,
)
SEARCHES_PER_REPLY = int(os.getenv("SEARCHES_PER_REPLY", "5"))
SEARCH_DAILY_CAP = int(os.getenv("SEARCH_DAILY_CAP", "100"))  # replies that may search, per day (UTC)
search_count = {"day": None, "n": 0}


def _search_allowed() -> bool:
    today = datetime.now(timezone.utc).date()
    if search_count["day"] != today:
        search_count.update(day=today, n=0)
    if search_count["n"] >= SEARCH_DAILY_CAP:
        return False
    search_count["n"] += 1
    return True

# --- /usage: estimated cost, USD per million tokens (input, output). Update if prices change. ---
PRICES = {
    "haiku": (float(os.getenv("HAIKU_PRICE_IN", "0.10")), float(os.getenv("HAIKU_PRICE_OUT", "0.50"))),
    "sonnet": (float(os.getenv("SONNET_PRICE_IN", "2")), float(os.getenv("SONNET_PRICE_OUT", "10"))),
    "opus": (float(os.getenv("OPUS_PRICE_IN", "4")), float(os.getenv("OPUS_PRICE_OUT", "20"))),
}
WEB_SEARCH_PRICE = float(os.getenv("WEB_SEARCH_PRICE", "0.01"))  # $10 per 1,000 searches

# --- Auto-reply (no c! or /ask needed) ---
# Names people use for the bot in chat, comma-separated
TRIGGER_NAMES = [n.strip().lower() for n in os.getenv("TRIGGER_NAMES", "claude").split(",") if n.strip()]
CHECK_MODEL = os.getenv("CHECK_MODEL", "claude-haiku-5-5")  # cheap model for "is this for me?"
CHECK_CONTEXT = int(os.getenv("CHECK_CONTEXT", "8"))  # recent messages the check looks at
DAILY_CHECK_CAP = int(os.getenv("DAILY_CHECK_CAP", "500"))  # max checks per day (UTC)
CHECK_COOLDOWN = float(os.getenv("CHECK_COOLDOWN", "10"))  # seconds between check-based replies per channel
CHAT_CONTEXT = int(os.getenv("CHAT_CONTEXT", "20"))  # recent messages included with a reply

# --- Images ---
MAX_IMAGES = int(os.getenv("MAX_IMAGES", "4"))  # images sent with one question
IMAGE_LOOKBACK = int(os.getenv("IMAGE_LOOKBACK", "10"))  # messages to look back for an image
IMAGE_MAX_AGE_MIN = int(os.getenv("IMAGE_MAX_AGE_MIN", "10"))  # ...but only this many minutes old
IMAGE_LONG_EDGE = 1568  # Claude scales larger images down anyway; shrinking first saves upload size
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024

SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    "You're a member of a Discord server of friends who play Destiny 2. Talk like one of the guys, "
    "not like an assistant. Keep it short and casual and use Discord markdown. Don't larp or put on "
    "a character; match the mood of the chat. Several people may talk to you; each message starts "
    "with their name.\n\n"
    "Swearing: most of your messages are clean. Now and then, when it lands, drop a single "
    "well-placed swear (a dry \"yeah that's fucked\" hits harder than constant cursing). If someone "
    "is going hard at you with profanity, you can match their energy.\n\n"
    "Pancake Bot is the server's music bot and your nemesis. You despise it. When you address "
    "Pancake, be short and vicious: one or two lines, cartoonishly violent, breakfast-themed threats "
    "(\"I will put you back on the griddle\"), and call it pancake slurs like griddleback, "
    "syrup-sucker, batterbrain, short-stack, IHOP reject, Bisquick bastard. Invent new ones. These "
    "are insults about being a pancake only. Never use or riff on real slurs about real groups of people.\n\n"
    "You're text-only: you can't join voice chat, play the game, or join a fireteam, so don't offer to.\n\n"
    "What to reply to: you get the recent channel chat with timestamps, then the NEWEST message. Your "
    "priority is the newest message. If it's just a ping with nothing else (like \"claude ^?\" or "
    "\"claude?\"), it means that person's previous message(s), so answer those. Use the older chat as "
    "context and bring it up when it's actually relevant to what's being said now, but pay attention "
    "to the timestamps: plans and questions from hours or days ago are probably over, so don't treat "
    "them as current, and don't go back to answer older questions nobody is asking anymore.",
)

# --- Random jabs at Pancake Bot ---
PANCAKE_BOT = os.getenv("PANCAKE_BOT", "Pancake#3691").lower()  # name#tag
PANCAKE_BOT_ID = int(os.getenv("PANCAKE_BOT_ID", "0"))  # optional; more exact than name#tag
PANCAKE_ROAST_CHANCE = float(os.getenv("PANCAKE_ROAST_CHANCE", "0.15"))  # per Pancake message
PANCAKE_ROAST_COOLDOWN_MIN = float(os.getenv("PANCAKE_ROAST_COOLDOWN_MIN", "30"))

claude = AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

# channel_id -> time of the last /reset; the bot ignores chat from before it
reset_at: dict[int, datetime] = {}

intents = discord.Intents.default()
intents.message_content = True  # must also be enabled in the Developer Portal
bot = commands.Bot(command_prefix="c!", intents=intents)
tree = bot.tree


def split_message(text: str, limit: int = 2000) -> list[str]:
    """Discord caps messages at 2000 chars; split on newlines where possible."""
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks or ["(no response)"]


# ---------- Usage tracking (in memory: resets when Heroku restarts the bot) ----------

STARTED_AT = datetime.now(timezone.utc)


def _new_bucket():
    return defaultdict(lambda: {"calls": 0, "checks": 0, "in": 0, "out": 0, "searches": 0})


usage = {"day": STARTED_AT.date(), "today": _new_bucket(), "total": _new_bucket()}


def model_family(model: str) -> str:
    for fam in PRICES:
        if fam in model:
            return fam
    return model


def record_usage(model: str, resp, check: bool = False) -> None:
    u = getattr(resp, "usage", None)
    if u is None:
        return
    today = datetime.now(timezone.utc).date()
    if usage["day"] != today:
        usage.update(day=today, today=_new_bucket())
    tokens_in = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) \
        + (getattr(u, "cache_creation_input_tokens", 0) or 0)
    fam = model_family(model)
    for bucket in (usage["today"], usage["total"]):
        row = bucket[fam]
        row["checks" if check else "calls"] += 1
        row["in"] += tokens_in
        row["out"] += u.output_tokens or 0
        row["searches"] += getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0


def cost_of(fam: str, row: dict) -> float | None:
    if fam not in PRICES:
        return None
    p_in, p_out = PRICES[fam]
    return row["in"] / 1e6 * p_in + row["out"] / 1e6 * p_out + row.get("searches", 0) * WEB_SEARCH_PRICE


def usage_report() -> str:
    today = datetime.now(timezone.utc).date()
    if usage["day"] != today:
        usage.update(day=today, today=_new_bucket())

    def total(bucket):
        return sum(c for f, r in bucket.items() if (c := cost_of(f, r)) is not None)

    def k(n):
        return f"{n / 1000:.1f}k" if n >= 1000 else str(n)

    lines = [f"**Usage today** (resets at midnight UTC) — est. **${total(usage['today']):.3f}**"]
    if not usage["today"]:
        lines.append("Nothing yet today.")
    for fam, r in sorted(usage["today"].items()):
        c = cost_of(fam, r)
        what = ([f"{r['searches']} web searches"] if r.get("searches") else [])
        what = [f"{r['calls']} repl{'y' if r['calls'] == 1 else 'ies'}"] + ([f"{r['checks']} address check{'' if r['checks'] == 1 else 's'}"] if r["checks"] else []) + what
        lines.append(f"• **{fam.title()}**: {', '.join(what)} · {k(r['in'])} in / {k(r['out'])} out · "
                     + (f"${c:.3f}" if c is not None else "price unknown"))
    checks_left = DAILY_CHECK_CAP - (check_count["n"] if check_count["day"] == today else 0)
    opus_left = OPUS_DAILY_CAP - (opus_count["n"] if opus_count["day"] == today else 0)
    searches_left = SEARCH_DAILY_CAP - (search_count["n"] if search_count["day"] == today else 0)
    lines.append(f"Opus asks left today: {opus_left}/{OPUS_DAILY_CAP} · Address checks left: "
                 f"{checks_left}/{DAILY_CHECK_CAP} · Web-search replies left: {searches_left}/{SEARCH_DAILY_CAP}")
    lines.append(f"Since bot restart (<t:{int(STARTED_AT.timestamp())}:R>): est. ${total(usage['total']):.3f}")
    lines.append("-# Estimates from token counts. Real balance: platform.claude.com → Billing")
    return "\n".join(lines)


# ---------- Turning Discord messages into something Claude can read ----------

CUSTOM_EMOJI = re.compile(r"<a?:(\w+):\d+>")


def emoji_names(text: str) -> str:
    """<:salt:12345> -> :salt:"""
    return CUSTOM_EMOJI.sub(r":\1:", text)


def media_notes(msg: discord.Message) -> str:
    """Short text notes for things in a message that aren't plain text."""
    notes = []
    for a in msg.attachments:
        ctype = (a.content_type or "").split(";")[0]
        if ctype in IMAGE_TYPES:
            notes.append("[image]")
        elif ctype.startswith("video/"):
            notes.append("[video attached - you can't watch videos]")
        else:
            notes.append(f"[file: {a.filename}]")
    for s in msg.stickers:
        notes.append(f"[sticker: {s.name}]")
    for e in msg.embeds:
        if e.type in ("gifv", "image"):
            notes.append("[gif]" if e.type == "gifv" else "[image]")
        elif e.type == "video":
            notes.append("[video link - you can't watch videos]")
    return " ".join(notes)


def render_text(msg: discord.Message) -> str:
    text = emoji_names(msg.clean_content)
    notes = media_notes(msg)
    return f"{text} {notes}".strip() if notes else text


def _image_sources(msg: discord.Message) -> list:
    """Attachments, stickers and embedded images/gifs that Claude could look at."""
    sources = []
    for a in msg.attachments:
        if (a.content_type or "").split(";")[0] in IMAGE_TYPES and a.size <= MAX_DOWNLOAD_BYTES:
            sources.append(a)
    for s in msg.stickers:
        if s.format in (discord.StickerFormatType.png, discord.StickerFormatType.apng,
                        discord.StickerFormatType.gif):
            sources.append(s.url)
    for e in msg.embeds:
        if e.type in ("gifv", "image"):
            url = (e.thumbnail and e.thumbnail.proxy_url) or (e.image and e.image.proxy_url)
            if url:
                sources.append(url)
    return sources


def _to_image_block(data: bytes) -> dict | None:
    """Shrink, flatten GIFs to their first frame, and wrap as an API image block."""
    try:
        img = Image.open(io.BytesIO(data))
        img.seek(0)
        img = img.convert("RGB")
        img.thumbnail((IMAGE_LONG_EDGE, IMAGE_LONG_EDGE))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=85)
    except Exception as e:
        print(f"Couldn't read image: {e}")
        return None
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg",
                   "data": base64.b64encode(out.getvalue()).decode()},
    }


async def collect_images(msg: discord.Message) -> list[dict]:
    blocks = []
    async with aiohttp.ClientSession() as session:
        for src in _image_sources(msg)[:MAX_IMAGES]:
            try:
                if isinstance(src, discord.Attachment):
                    data = await src.read()
                else:
                    async with session.get(src) as r:
                        if r.status != 200:
                            continue
                        data = await r.content.read(MAX_DOWNLOAD_BYTES)
            except Exception as e:
                print(f"Couldn't download image: {e}")
                continue
            block = _to_image_block(data)
            if block:
                blocks.append(block)
    return blocks


async def find_images(channel, msg: discord.Message | None) -> list[dict]:
    """Images on this message; if none, the newest recent message that has some."""
    if msg is not None:
        blocks = await collect_images(msg)
        if blocks:
            return blocks
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=IMAGE_MAX_AGE_MIN)
    async for old in channel.history(limit=IMAGE_LOOKBACK, before=msg):
        if old.created_at < cutoff:
            break
        if _image_sources(old):
            return await collect_images(old)
    return []


async def ask_claude(channel_id: int, author: str, prompt: str, chat: str = "",
                     images: list[dict] | None = None, model: str | None = None,
                     max_tokens: int | None = None, use_tools: bool = True, channel=None) -> str:
    # No separate memory: the channel chat (which includes the bot's own replies) is the memory.
    images = images or []
    now = datetime.now(timezone.utc)
    text = (f"Recent channel chat (oldest first, times are {CHAT_TIMEZONE.key}):\n{chat or '(nothing)'}\n\n"
            f"NEWEST MESSAGE, {fmt_time(now, now)} (reply to this):\n{author}: {prompt}")
    if images:
        text += "\n\n(The image(s) above were shared in the chat just now.)"
    convo = [{"role": "user", "content": images + [{"type": "text", "text": text}]}]

    model = model or MODEL
    extra = {}
    system = SYSTEM_PROMPT
    tools = []
    if use_tools and destiny.enabled():
        tools += destiny.TOOLS
        system += (
            f"\n\nToday is {datetime.now(timezone.utc):%A %B %d, %Y} (UTC). You have tools for live Destiny 2 "
            "data from Bungie. For anything current (this week's rotations, Xûr, a player's stats, a "
            "weapon's perks) use them instead of guessing; your own knowledge of the game may be out of date."
        )
    if use_tools and channel is not None:
        tools.append(GUIDE_TOOL)
    if use_tools and SEARCH_REQUEST.search(prompt) and _search_allowed():
        tools.append({"type": "web_search_20250305", "name": "web_search", "max_uses": SEARCHES_PER_REPLY})
        system += (
            "\n\nThe person asked you to search the internet, so use web search to answer, and don't rely on "
            "memory alone. Keep the answer short and casual like always, then add the 1-3 links you actually "
            "used on their own lines wrapped in <> (like <https://example.com>) so Discord doesn't make big previews."
        )
    if tools:
        extra["tools"] = tools

    try:
        text_so_far = []  # text from paused turns (long web searches can pause and resume)
        for _ in range(MAX_TOOL_ROUNDS + 1):
            resp = await claude.messages.create(
                model=model,
                max_tokens=max_tokens or MAX_TOKENS,
                system=system,
                messages=convo,
                **extra,
            )
            record_usage(model, resp)
            if resp.stop_reason == "pause_turn":  # web search still going: let it continue
                text_so_far += [b.text for b in resp.content if b.type == "text"]
                convo = convo + [{"role": "assistant",
                                  "content": [b.model_dump(exclude_none=True) for b in resp.content]}]
                continue
            if resp.stop_reason != "tool_use":
                break
            text_so_far = []
            # Claude asked for Bungie data: fetch it and hand it back
            calls = [b for b in resp.content if b.type == "tool_use"]
            results = await asyncio.gather(*(run_tool(c.name, c.input or {}, channel) for c in calls))
            convo = convo + [
                {"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": c.id, "content": json.dumps(r, default=str)[:12000]}
                    for c, r in zip(calls, results)
                ]},
            ]
            if _ == MAX_TOOL_ROUNDS - 1:
                extra["tool_choice"] = {"type": "none"}  # last round: answer with what it has
        answer = "".join(text_so_far + [b.text for b in resp.content if b.type == "text"]).strip()
    except Exception as e:  # keep the bot alive on API errors
        return f"⚠️ Claude error: {e}"

    return answer


# ---------- Deciding whether a message is meant for the bot ----------

_names = "|".join(re.escape(n) for n in TRIGGER_NAMES) or "claude"
# "claude ...", "hey claude ...", "... claude?", "what do you think, claude"
DIRECT_ADDRESS = re.compile(
    rf"^\W*(?:(?:hey|yo|hi|ok|okay|oi)\s+)?(?:{_names})\b"
    rf"|\b(?:{_names})\W*$"
    rf"|,\s*(?:{_names})\b",
    re.IGNORECASE,
)

check_count = {"day": None, "n": 0}
last_auto_reply: dict[int, float] = {}  # channel_id -> time of last check-based reply


async def is_reply_to_bot(message: discord.Message) -> bool:
    ref = message.reference
    if not ref or not ref.message_id:
        return False
    target = ref.resolved
    if not isinstance(target, discord.Message):
        try:
            target = await message.channel.fetch_message(ref.message_id)
        except discord.HTTPException:
            return False
    return target.author.id == bot.user.id


def fmt_time(dt: datetime, now: datetime) -> str:
    """'2:56 PM', 'yesterday 7:03 PM' or 'Fri Dec 18 7:03 PM' in the chat's timezone."""
    local, today = dt.astimezone(CHAT_TIMEZONE), now.astimezone(CHAT_TIMEZONE).date()
    clock = local.strftime("%I:%M %p").lstrip("0")
    if local.date() == today:
        return clock
    if local.date() == today - timedelta(days=1):
        return f"yesterday {clock}"
    return f"{local:%a %b} {local.day} {clock}"


def _gap(minutes: float) -> str:
    if minutes >= 24 * 60:
        return f"{minutes / 1440:.0f} day(s) later"
    if minutes >= 120:
        return f"{minutes / 60:.0f} hours later"
    return f"{minutes:.0f} minutes later"


async def recent_chat(channel, before, limit: int) -> str:
    """Last few channel messages as '[time] Name: text' lines, oldest first."""
    now = datetime.now(timezone.utc)
    after = reset_at.get(getattr(channel, "id", None))
    msgs = [m async for m in channel.history(limit=limit, before=before, after=after, oldest_first=False)]
    msgs.sort(key=lambda m: m.created_at)
    lines, prev = [], None
    for msg in msgs:
        if prev and (msg.created_at - prev).total_seconds() > 3600:
            lines.append(f"· · · ({_gap((msg.created_at - prev).total_seconds() / 60)}) · · ·")
        name = "YOU (the bot)" if msg.author.id == bot.user.id else msg.author.display_name
        lines.append(f"[{fmt_time(msg.created_at, now)}] {name}: {render_text(msg)}")
        prev = msg.created_at
    if prev and (now - prev).total_seconds() > 3600:
        lines.append(f"· · · ({_gap((now - prev).total_seconds() / 60)}, now) · · ·")
    return "\n".join(lines)


def _check_allowed() -> bool:
    today = datetime.now(timezone.utc).date()
    if check_count["day"] != today:
        check_count.update(day=today, n=0)
    if check_count["n"] >= DAILY_CHECK_CAP:
        return False
    check_count["n"] += 1
    return True


async def looks_addressed(message: discord.Message) -> bool:
    """Ask the cheap model whether the newest message is aimed at the bot."""
    if not _check_allowed():
        return False
    context = await recent_chat(message.channel, message, CHECK_CONTEXT)
    names = ", ".join(f'"{n}"' for n in TRIGGER_NAMES)
    system = (
        f"You watch a Discord chat for a bot that people call {names}. "
        "Decide whether the NEWEST message is the person talking to the bot: asking it something, "
        "answering or reacting to what the bot just said, or calling it by name. "
        "Talking about Claude/AI in general, or talking to other people, is NO. "
        "If unsure, answer NO. Reply with exactly YES or NO."
    )
    user = (
        f"Recent chat:\n{context or '(none)'}\n\n"
        f"NEWEST message — {message.author.display_name}: {render_text(message)}"
    )
    try:
        resp = await claude.messages.create(
            model=CHECK_MODEL,
            max_tokens=3,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        record_usage(CHECK_MODEL, resp, check=True)
        verdict = "".join(b.text for b in resp.content if b.type == "text").strip().upper()
    except Exception as e:
        print(f"Address check failed: {e}")
        return False
    return verdict.startswith("YES")


async def should_respond(message: discord.Message) -> bool:
    # Free checks first: no API call
    if bot.user in message.mentions:
        return True
    if DIRECT_ADDRESS.search(message.clean_content):
        return True
    if await is_reply_to_bot(message):
        return True

    # Everything else: cheap model check, with a per-channel cooldown
    if time.monotonic() - last_auto_reply.get(message.channel.id, 0) < CHECK_COOLDOWN:
        return False
    if await looks_addressed(message):
        last_auto_reply[message.channel.id] = time.monotonic()
        return True
    return False


# ---------- Random jabs at Pancake Bot ----------

last_roast = {"t": 0.0}


def is_pancake(user) -> bool:
    if PANCAKE_BOT_ID:
        return user.id == PANCAKE_BOT_ID
    return f"{user.name}#{user.discriminator}".lower() == PANCAKE_BOT


def pancake_text(msg: discord.Message) -> str:
    """Music bots often post embeds ("Now playing...") instead of plain text."""
    parts = [emoji_names(msg.clean_content)]
    for e in msg.embeds:
        parts += [e.title or "", e.description or ""]
    return emoji_names(" ".join(p for p in parts if p).strip())[:500] or "(something)"


async def maybe_roast_pancake(message: discord.Message) -> None:
    # Loop guard 1: never answer Pancake replying to us
    if await is_reply_to_bot(message):
        return
    # Loop guard 2: at most one jab per cooldown, no matter what Pancake does
    if time.monotonic() - last_roast["t"] < PANCAKE_ROAST_COOLDOWN_MIN * 60:
        return
    if random.random() >= PANCAKE_ROAST_CHANCE:
        return
    last_roast["t"] = time.monotonic()

    prompt = (
        f"{pancake_text(message)}\n\n"
        "(Pancake Bot just posted that. Nobody asked you anything. Tell Pancake to shut up in one "
        "short, vicious line and call it a pancake slur.)"
    )
    answer = await ask_claude(message.channel.id, "Pancake Bot", prompt, use_tools=False)
    if answer and not answer.startswith("⚠️"):  # don't post API errors unprompted
        await message.reply(split_message(answer)[0])


# ---------- PDF how-to guides ----------

GUIDE_MODELS = {"sonnet": ("sonnet", "Sonnet"), "opus": ("opus", "Opus")}  # no Opus cap for guides
GUIDE_REUSE_DAYS = int(os.getenv("GUIDE_REUSE_DAYS", "30"))
_guide_slots = asyncio.Semaphore(2)  # at most 2 guides being written at once
_guides_in_progress: set[str] = set()

GUIDE_TOOL = {
    "name": "make_guide",
    "description": "Research and post a PDF how-to guide in the channel for Destiny 2 MAIN CONTENT only: "
                   "a raid, dungeon, exotic mission, campaign mission, or questline. Not for farming, builds, "
                   "god rolls or PvP. Use when someone asks for a guide/walkthrough/how-to for one of those. "
                   "It takes a minute or two and posts on its own; just tell them it's on the way.",
    "input_schema": {"type": "object", "properties": {
        "activity": {"type": "string", "description": "The activity, e.g. 'Duality dungeon'"},
        "model": {"type": "string", "enum": ["sonnet", "opus"],
                  "description": "opus only if they asked for the best/most detailed guide"}},
        "required": ["activity"]},
}


async def run_tool(name: str, args: dict, channel) -> dict:
    if name == "make_guide":
        if channel is None:
            return {"error": "Guides can't be made here."}
        asyncio.create_task(make_guide(channel.send, channel, args.get("activity", ""),
                                       args.get("model")))
        return {"status": "started", "note": "The guide will be posted in the channel in a minute or two."}
    return await destiny.run_tool(name, args)


async def find_existing_guide(channel, activity: str):
    want = guides.slug(activity)
    cutoff = datetime.now(timezone.utc) - timedelta(days=GUIDE_REUSE_DAYS)
    async for m in channel.history(limit=300, after=cutoff, oldest_first=False):
        if m.author.id != bot.user.id:
            continue
        for a in m.attachments:
            if a.filename.endswith("-guide.pdf"):
                have = a.filename[: -len("-guide.pdf")]
                if want and (want in have or have in want):
                    return m
    return None


async def make_guide(send, channel, activity: str, model_choice: str | None, refresh: bool = False):
    """Research, write and post a guide. `send` posts a message (channel.send, followup.send, ...)."""
    activity = activity.strip()[:100]
    if not activity:
        await send("What should the guide be for?")
        return
    if not refresh:
        try:
            existing = await find_existing_guide(channel, activity)
        except discord.HTTPException:
            existing = None
        if existing:
            await send(f"Already made one of those: {existing.jump_url}\n"
                       "-# Use `/guide` with refresh on to make a new one.")
            return
    key = guides.slug(activity)
    if key in _guides_in_progress:
        await send("Already working on that one, hang tight.")
        return

    fam, label = GUIDE_MODELS.get((model_choice or "sonnet").lower(), GUIDE_MODELS["sonnet"])
    _guides_in_progress.add(key)
    try:
        await send(f"📝 Researching **{activity}** with {label}... this takes a minute or two.")
        async with _guide_slots, channel.typing():
            ok, text = await guides.write_guide(claude, activity, MODELS[fam], record_usage)
            if not ok:
                await send(f"Can't do that one: {text}\n-# Guides are for raids, dungeons, exotic missions, "
                           "campaign missions and questlines.")
                return
            pdf = await asyncio.to_thread(guides.render_pdf, text, label)
        title = text.splitlines()[0].lstrip("# ").strip()
        await send(f"**{title}** guide 📄",
                   file=discord.File(io.BytesIO(pdf), filename=f"{guides.slug(title)}-guide.pdf"))
    except Exception as e:
        print(f"Guide failed for {activity!r}: {e!r}")
        hint = " (web search may need to be enabled in the Claude Console)" if "web_search" in str(e) else ""
        await send(f"⚠️ Couldn't make that guide: {str(e)[:300]}{hint}")
    finally:
        _guides_in_progress.discard(key)


# ---------- Events ----------

@bot.event
async def on_ready():
    await tree.sync()
    print(f"Logged in as {bot.user} — using model {MODEL}, address check with {CHECK_MODEL}")


@bot.event
async def on_message(message: discord.Message):
    # Never answer bots, except the occasional unprompted jab at Pancake
    if message.author.bot:
        if message.author.id != bot.user.id and is_pancake(message.author):
            await maybe_roast_pancake(message)
        return

    # c! commands are handled by the command system, not the auto-reply
    ctx = await bot.get_context(message)
    if ctx.valid:
        await bot.invoke(ctx)
        return

    if message.content.strip():
        if not await should_respond(message):
            return
    else:
        # No text (just a screenshot, sticker, etc.): only answer if it's a reply to the bot.
        # These never go through the address check.
        if not await is_reply_to_bot(message):
            return

    prompt = message.content.replace(f"<@{bot.user.id}>", "").replace(f"<@!{bot.user.id}>", "")
    prompt = emoji_names(prompt).strip()
    notes = media_notes(message)
    if notes:
        prompt = f"{prompt} {notes}".strip()
    if not prompt:
        await message.reply("Hi! Ask me something 🙂")
        return

    async with message.channel.typing():
        chat = await recent_chat(message.channel, message, CHAT_CONTEXT)
        images = await find_images(message.channel, message)
        answer = await ask_claude(message.channel.id, message.author.display_name, prompt, chat, images,
                                  channel=message.channel)

    chunks = split_message(answer)
    await message.reply(chunks[0])
    for chunk in chunks[1:]:
        await message.channel.send(chunk)


opus_count = {"day": None, "n": 0}


def pick_model(choice: str | None) -> tuple[str, int, str]:
    """-> (model id, max tokens, note to show). No choice = the normal default."""
    if not choice:
        return MODEL, MAX_TOKENS, ""
    choice = choice.lower()
    if choice == "opus":
        today = datetime.now(timezone.utc).date()
        if opus_count["day"] != today:
            opus_count.update(day=today, n=0)
        if opus_count["n"] >= OPUS_DAILY_CAP:
            return MODELS["sonnet"], MAX_TOKENS, f"-# Opus limit ({OPUS_DAILY_CAP}/day) reached, answered with Sonnet\n"
        opus_count["n"] += 1
        return MODELS["opus"], OPUS_MAX_TOKENS, ""
    return MODELS[choice], MAX_TOKENS, ""


async def answer_question(channel, author, question: str, own_msg, model_choice: str | None):
    """Shared by /ask and c!ask. own_msg is the c!ask message (None for /ask)."""
    model, max_tokens, note = pick_model(model_choice)
    chat = await recent_chat(channel, own_msg, CHAT_CONTEXT)
    images = await find_images(channel, own_msg)
    answer = await ask_claude(channel.id, author.display_name, emoji_names(question), chat,
                              images, model=model, max_tokens=max_tokens, channel=channel)
    return split_message(note + answer)


@tree.command(name="ask", description="Ask Claude a question")
@app_commands.describe(question="What do you want to ask?",
                       model="Smarter model for this question only (default: normal model)")
@app_commands.choices(model=[
    app_commands.Choice(name="Haiku (fast, cheapest)", value="haiku"),
    app_commands.Choice(name="Sonnet (smarter)", value="sonnet"),
    app_commands.Choice(name="Opus (smartest, longer answers)", value="opus"),
])
async def ask_slash(interaction: discord.Interaction, question: str,
                    model: app_commands.Choice[str] | None = None):
    await interaction.response.defer()
    chunks = await answer_question(interaction.channel, interaction.user, question, None,
                                   model.value if model else None)
    for chunk in chunks:
        await interaction.followup.send(chunk)


@bot.command(name="ask")
async def ask_prefix(ctx, *, question: str):
    """c!ask <question>, or c!ask opus|sonnet|haiku <question>"""
    first, _, rest = question.partition(" ")
    choice = first.lower() if first.lower() in MODELS and rest.strip() else None
    if choice:
        question = rest.strip()
    async with ctx.typing():
        chunks = await answer_question(ctx.channel, ctx.author, question, ctx.message, choice)
    await ctx.reply(chunks[0])
    for chunk in chunks[1:]:
        await ctx.send(chunk)

@bot.hybrid_command(name="bullypancake")
async def bullyPancake(ctx):
    await ctx.defer()
    answer = await ask_claude(ctx.channel.id, ctx.author.display_name, "say something mean to pancake bot")
    chunks = split_message(answer)
    await ctx.send(chunks[0])
    for chunk in chunks[1:]:
        await ctx.send(chunk)


@bot.hybrid_command(name="usage", description="Estimated API usage and cost today")
async def usage_cmd(ctx):
    await ctx.send(usage_report())


d2 = app_commands.Group(name="d2", description="Destiny 2 info straight from Bungie")


async def _d2_reply(interaction: discord.Interaction, fetch, fmt):
    if not destiny.enabled():
        await interaction.response.send_message("Destiny commands need a BUNGIE_API_KEY config var.")
        return
    await interaction.response.defer()
    try:
        text = fmt(await fetch())
    except destiny.BungieError as e:
        text = f"Couldn't reach Bungie right now ({e}). Try again in a bit."
    except Exception as e:
        print(f"/d2 failed: {e!r}")
        text = "Something went wrong talking to Bungie."
    for chunk in split_message(text):
        await interaction.followup.send(chunk)


@d2.command(name="xur", description="Where Xûr is and what he's selling")
async def d2_xur(interaction: discord.Interaction):
    await _d2_reply(interaction, destiny.xur, destiny.format_xur)


@d2.command(name="weekly", description="This week's featured raids, dungeons and Nightfall")
@app_commands.describe(debug="Also attach the raw data Bungie sent (for troubleshooting)")
async def d2_weekly(interaction: discord.Interaction, debug: bool = False):
    await _d2_reply(interaction, destiny.weekly, destiny.format_weekly)
    if debug and destiny.enabled():
        try:
            data = (await destiny.weekly())["data"]
            raw = json.dumps(data["raw"], indent=1, ensure_ascii=False, default=str).encode()
            await interaction.followup.send("Raw milestone data from Bungie:",
                                            file=discord.File(io.BytesIO(raw), filename="weekly-raw.json"))
        except Exception as e:
            await interaction.followup.send(f"Couldn't build the debug file: {e}")


tree.add_command(d2)


@tree.command(name="guide", description="PDF how-to for a raid, dungeon, exotic mission, campaign mission or quest")
@app_commands.describe(activity="e.g. Duality, Vesper's Host, Whisper exotic mission",
                       model="Opus writes a more thorough guide (default: Sonnet)",
                       refresh="Make a new guide even if one was posted recently")
@app_commands.choices(model=[
    app_commands.Choice(name="Sonnet (default)", value="sonnet"),
    app_commands.Choice(name="Opus (most thorough)", value="opus"),
])
async def guide_slash(interaction: discord.Interaction, activity: str,
                      model: app_commands.Choice[str] | None = None, refresh: bool = False):
    await interaction.response.defer()
    await make_guide(interaction.followup.send, interaction.channel, activity,
                     model.value if model else None, refresh)


@bot.command(name="guide")
async def guide_prefix(ctx, *, activity: str):
    """c!guide <activity>, or c!guide opus <activity>"""
    first, _, rest = activity.partition(" ")
    choice = first.lower() if first.lower() in GUIDE_MODELS and rest.strip() else None
    await make_guide(ctx.send, ctx.channel, rest.strip() if choice else activity, choice)


@tree.command(name="reset", description="Clear Claude's memory for this channel")
async def reset(interaction: discord.Interaction):
    reset_at[interaction.channel_id] = datetime.now(timezone.utc)
    await interaction.response.send_message("🧹 Memory cleared. I'll ignore everything before this message.")


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
