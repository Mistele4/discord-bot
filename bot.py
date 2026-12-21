"""
Claude Discord bot
- Talk to it naturally: say "claude ...", @mention it, or reply to one of its messages.
  Other messages get a quick, cheap check to see if they're aimed at the bot.
- c!ask / /ask always get an answer
- Remembers the last few messages per channel so it can follow a conversation
- /reset clears that channel's memory
"""

import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1024"))
HISTORY_TURNS = int(os.getenv("HISTORY_TURNS", "10"))  # messages kept per channel

# --- Auto-reply (no c! or /ask needed) ---
# Names people use for the bot in chat, comma-separated
TRIGGER_NAMES = [n.strip().lower() for n in os.getenv("TRIGGER_NAMES", "claude").split(",") if n.strip()]
CHECK_MODEL = os.getenv("CHECK_MODEL", "claude-haiku-5-5")  # cheap model for "is this for me?"
CHECK_CONTEXT = int(os.getenv("CHECK_CONTEXT", "8"))  # recent messages the check looks at
DAILY_CHECK_CAP = int(os.getenv("DAILY_CHECK_CAP", "500"))  # max checks per day (UTC)
CHECK_COOLDOWN = float(os.getenv("CHECK_COOLDOWN", "10"))  # seconds between check-based replies per channel
CHAT_CONTEXT = int(os.getenv("CHAT_CONTEXT", "20"))  # recent messages included with a reply

SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    "You are a bot in a Discord server that likes to play Destiny 2 and roast Pancake Bot-dont larp but match the mood if its there. "
    "Keep answers concise and use Discord markdown. "
    "Several different users may talk to you; each message starts with their name.",
)

claude = AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

# channel_id -> recent messages in Anthropic format
history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_TURNS))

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


async def ask_claude(channel_id: int, author: str, prompt: str, chat: str = "") -> str:
    msgs = history[channel_id]
    user_turn = {"role": "user", "content": f"{author}: {prompt}"}
    second_turn = {"role": "user", "content": f"Recent channel chat: \n{chat}\n\n{author}: {prompt}"}

    # Only save to memory once Claude answers; the API needs the
    # conversation to start with a user turn
    convo = (list(msgs) + [second_turn])[-HISTORY_TURNS:]
    while convo and convo[0]["role"] != "user":
        convo.pop(0)

    try:
        resp = await claude.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            messages=convo,
        )
        answer = "".join(b.text for b in resp.content if b.type == "text").strip()
    except Exception as e:  # keep the bot alive on API errors
        return f"⚠️ Claude error: {e}"

    msgs.append(user_turn)
    msgs.append({"role": "assistant", "content": answer or "(no response)"})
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


async def recent_chat(channel, before, limit: int) -> str:
    """Last few channel messages as 'Name: text' lines, oldest first."""
    lines = []
    async for msg in channel.history(limit=limit, before=before):
        name = "YOU (the bot)" if msg.author.id == bot.user.id else msg.author.display_name
        lines.insert(0, f"{name}: {msg.clean_content}")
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
        f"NEWEST message — {message.author.display_name}: {message.clean_content}"
    )
    try:
        resp = await claude.messages.create(
            model=CHECK_MODEL,
            max_tokens=3,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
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


# ---------- Events ----------

@bot.event
async def on_ready():
    await tree.sync()
    print(f"Logged in as {bot.user} — using model {MODEL}, address check with {CHECK_MODEL}")


@bot.event
async def on_message(message: discord.Message):
    # Never answer bots (this also stops bot-vs-bot loops, e.g. with Pancake)
    if message.author.bot:
        return

    # c! commands are handled by the command system, not the auto-reply
    ctx = await bot.get_context(message)
    if ctx.valid:
        await bot.invoke(ctx)
        return

    if not message.content.strip() or not await should_respond(message):
        return

    prompt = (
        message.content.replace(f"<@{bot.user.id}>", "")
        .replace(f"<@!{bot.user.id}>", "")
        .strip()
    )
    if not prompt:
        await message.reply("Hi! Ask me something 🙂")
        return

    async with message.channel.typing():
        chat = await recent_chat(message.channel, message, CHAT_CONTEXT)
        answer = await ask_claude(message.channel.id, message.author.display_name, prompt, chat)

    chunks = split_message(answer)
    await message.reply(chunks[0])
    for chunk in chunks[1:]:
        await message.channel.send(chunk)


@bot.hybrid_command(name="ask", description="Ask Claude a question")
@app_commands.describe(question="What do you want to ask?")
async def ask(ctx, *, question:str):
    await ctx.defer()

    msgs = []
    async for msg in ctx.channel.history(limit=20):
        msgs.insert(0, f"{msg.author.display_name}: {msg.content}")
    chat = '\n'.join(msgs)
    answer = await ask_claude(ctx.channel.id, ctx.author.display_name, question, chat)
    chunks = split_message(answer)
    await ctx.send(chunks[0])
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


@tree.command(name="reset", description="Clear Claude's memory for this channel")
async def reset(interaction: discord.Interaction):
    history.pop(interaction.channel_id, None)
    await interaction.response.send_message("🧹 Memory cleared for this channel.")


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
