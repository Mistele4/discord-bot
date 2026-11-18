"""
Claude Discord bot
- @mention the bot in any channel it can see, or use /ask
- Remembers the last few messages per channel so it can follow a conversation
- /reset clears that channel's memory
"""

import os
from collections import defaultdict, deque

import discord
from discord import app_commands
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1024"))
HISTORY_TURNS = int(os.getenv("HISTORY_TURNS", "10"))  # messages kept per channel

SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    "You are a helpful, friendly assistant in a Discord server. "
    "Keep answers concise and use Discord markdown. "
    "Several different users may talk to you; each message starts with their name.",
)

claude = AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

# channel_id -> recent messages in Anthropic format
history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_TURNS))

intents = discord.Intents.default()
intents.message_content = True  # must also be enabled in the Developer Portal
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)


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


async def ask_claude(channel_id: int, author: str, prompt: str) -> str:
    msgs = history[channel_id]
    user_turn = {"role": "user", "content": f"{author}: {prompt}"}

    # Only save to memory once Claude answers; the API needs the
    # conversation to start with a user turn
    convo = (list(msgs) + [user_turn])[-HISTORY_TURNS:]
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


@client.event
async def on_ready():
    await tree.sync()
    print(f"Logged in as {client.user} — using model {MODEL}")


@client.event
async def on_message(message: discord.Message):
    if message.author.bot or client.user not in message.mentions:
        return

    prompt = (
        message.content.replace(f"<@{client.user.id}>", "")
        .replace(f"<@!{client.user.id}>", "")
        .strip()
    )
    if not prompt:
        await message.reply("Hi! Ask me something 🙂")
        return

    async with message.channel.typing():
        answer = await ask_claude(message.channel.id, message.author.display_name, prompt)

    chunks = split_message(answer)
    await message.reply(chunks[0])
    for chunk in chunks[1:]:
        await message.channel.send(chunk)


@tree.command(name="ask", description="Ask Claude a question")
@app_commands.describe(question="What do you want to ask?")
async def ask(interaction: discord.Interaction, question: str):
    await interaction.response.defer(thinking=True)
    answer = await ask_claude(interaction.channel_id, interaction.user.display_name, question)
    chunks = split_message(f"**{interaction.user.display_name}:** {question}\n\n{answer}")
    await interaction.followup.send(chunks[0])
    for chunk in chunks[1:]:
        await interaction.followup.send(chunk)


@tree.command(name="reset", description="Clear Claude's memory for this channel")
async def reset(interaction: discord.Interaction):
    history.pop(interaction.channel_id, None)
    await interaction.response.send_message("🧹 Memory cleared for this channel.")


if __name__ == "__main__":
    client.run(DISCORD_TOKEN)
