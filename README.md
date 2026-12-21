# Claude Discord Bot

Just talk to it: start a message with "claude" (`claude what's a good pizza topping?`), @mention it, or reply to one of its messages. Other messages get a quick check with a cheap model (Haiku) to see if they're meant for the bot; if it isn't sure, it stays quiet. `c!ask` / `/ask` always get an answer. Pick a smarter model for one question with the `/ask` **model** option, or `c!ask opus <question>` (also `sonnet`, `haiku`). Opus is limited to `OPUS_DAILY_CAP` asks per day (default 50) and then falls back to Sonnet. `/reset` clears its memory for a channel. `/usage` (or `c!usage`) shows estimated tokens and cost for today by model, plus how many Opus asks and address checks are left. It's an estimate from token counts that resets when the bot restarts; your real balance is on the Billing page at platform.claude.com.

The address check is capped at `DAILY_CHECK_CAP` per day (default 500) and won't trigger more than once every `CHECK_COOLDOWN` seconds per channel (default 10).

## Destiny 2 (optional)
Set `BUNGIE_API_KEY` (free from https://www.bungie.net/en/Application, OAuth type "Not applicable") and:
- Ask naturally: "claude what's the featured raid this week", "claude where's xur", "claude stats for Name#1234", "claude god roll for Fatebringer". Claude looks it up from Bungie.
- `/d2 weekly` shows this week's raids, dungeons and Nightfall. `/d2 xur` shows Xûr's location and stock.

Results are cached until reset, and if Bungie's API errors, the bot shows the last good data with its date.

## Web search
Ask it to search ("claude google the new patch notes", "look it up", "check online if servers are down", "internet search ...") and it searches the web for that reply and links its sources. Normal messages never search. Limited to `SEARCH_DAILY_CAP` searching replies per day (default 100), up to `SEARCHES_PER_REPLY` searches each (default 5). Web search must be allowed for your organization in the Claude Console.

## PDF guides
`/guide <activity>` (or `c!guide`, or "claude make a guide for Duality") researches the activity on the web and posts a PDF how-to. Only main content: raids, dungeons, exotic missions, campaign missions and questlines. Sonnet by default, Opus optional (doesn't count toward the Opus cap). If a guide for the same thing was posted in the channel in the last 30 days, the bot links that one instead; use `refresh` to make a new one. Web search must be allowed for your organization in the Claude Console.

## 1. Create the Discord bot
1. Go to https://discord.com/developers/applications → **New Application**.
2. **Bot** tab → **Reset Token** → copy the token.
3. Same tab, turn on **Message Content Intent** → Save.
4. **OAuth2 → URL Generator**: tick `bot` and `applications.commands`.
   Bot permissions: *Send Messages*, *Read Message History*, *View Channels*.
5. Open the generated URL and add the bot to your server.

## 2. Get an Anthropic API key
1. Sign up at https://console.anthropic.com (separate from your claude.ai subscription).
2. Add some credits under **Billing** (pay-as-you-go; set a spend limit to be safe).
3. **API Keys** → create a key and copy it.

## 3. Run it
Requires Python 3.10+.

```bash
pip install -r requirements.txt
cp .env.example .env      # on Windows: copy .env.example .env
# edit .env and paste in both keys
python bot.py
```

You should see `Logged in as ...`. Slash commands can take a minute to appear the first time.

## Keeping it online 24/7
The bot only runs while `python bot.py` is running. For always-on hosting, use a small VPS, a Raspberry Pi, or a host like Railway / Fly.io and set the two keys as environment variables there.

## Cost tips
- `claude-haiku-5-5` is the cheapest model; change `CLAUDE_MODEL` in `.env`.
- Lower `MAX_TOKENS` / `CHAT_CONTEXT` (messages of chat the bot reads, default 20) to spend less per message.
