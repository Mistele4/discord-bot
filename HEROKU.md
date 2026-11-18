# Deploying the bot to Heroku (no command line needed)

## 0. Before you start
You need these ready from the main README:
- Your **Discord bot token** (with Message Content Intent turned on, and the bot invited to your server)
- Your **Anthropic API key** (from platform.claude.com, with some credit)

## 1. Get the student credit
1. Go to https://education.github.com/pack and verify with your school email.
2. In the pack, find the **Heroku** offer and claim it. This links a Heroku account and gives you $13/month for 24 months.
3. Heroku will ask for a card to verify you. Normal usage of this bot stays inside the credit.

## 2. Put the code on GitHub
1. Make a GitHub account if you don't have one.
2. Click **New repository**, name it something like `claude-discord-bot`, and pick **Private**.
3. Click **uploading an existing file** and drag in these files:
   `bot.py`, `requirements.txt`, `Procfile`, `.python-version`, `.gitignore`, `.env.example`, `README.md`
4. **Do NOT upload `.env`.** It holds your keys. On Heroku, you enter the keys in the dashboard instead.
5. Click **Commit changes**.

Tip: files starting with a dot (`.python-version`, `.gitignore`) can be hidden on Mac/Windows. On Mac press Cmd+Shift+. in Finder to show them. On Windows, in File Explorer go to View > Show > Hidden items.

## 3. Create the Heroku app
1. Log in at https://dashboard.heroku.com and click **New → Create new app**.
2. Pick a name (e.g. `marks-claude-bot`) and the United States region, then click **Create app**.

## 4. Add your keys
1. In the app, open the **Settings** tab and click **Reveal Config Vars**.
2. Add these (KEY on the left, value on the right):
   | KEY | VALUE |
   |---|---|
   | `DISCORD_BOT_TOKEN` | your Discord bot token |
   | `ANTHROPIC_API_KEY` | your Anthropic API key |
   | `CLAUDE_MODEL` | `claude-haiku-5-5` (optional, cheapest) |

## 5. Connect GitHub and deploy
1. Open the **Deploy** tab. Under *Deployment method*, choose **GitHub** and connect your account.
2. Search for your repo and click **Connect**.
3. (Optional) Click **Enable Automatic Deploys** so every change you push to GitHub redeploys.
4. Scroll down and click **Deploy Branch**. Wait for "Your app was successfully deployed."

## 6. Turn the bot on
1. Open the **Resources** tab.
2. Under *Eco Dynos* / *Basic Dynos*, choose a plan. **Eco ($5/mo)** or **Basic ($7/mo)** both fit inside the $13 credit.
3. You'll see a `worker python bot.py` line. Click the pencil icon, flip the switch **on**, and click **Confirm**.
4. If a `web` line appears, make sure it's **off**. The bot doesn't need it.

## 7. Check it's working
- Click **More → View logs** (top right). You should see `Logged in as YourBot#1234`.
- In Discord, @mention the bot or try `/ask`. Slash commands can take a few minutes to appear the first time.

## Troubleshooting
| What you see | Fix |
|---|---|
| `KeyError: 'DISCORD_BOT_TOKEN'` in logs | Config var name is misspelled, or missing |
| `PrivilegedIntentsRequired` | Turn on Message Content Intent in the Discord Developer Portal, then restart (More → Restart all dynos) |
| Bot replies "⚠️ Claude error … credit" | Add credit at platform.claude.com → Settings → Billing |
| Nothing in logs, bot offline | The worker isn't switched on in the Resources tab |

## Changing settings later
Edit a Config Var in Settings, and Heroku restarts the bot automatically. To change the code, edit the file on GitHub. If automatic deploys are on, Heroku redeploys by itself. If not, click **Deploy Branch** again.
