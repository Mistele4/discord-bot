# Claude Discord Bot

Mention the bot (`@Claude what's a good pizza topping?`) or use `/ask`. `/reset` clears its memory for a channel.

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
- Lower `MAX_TOKENS` / `HISTORY_TURNS` to spend less per message.
