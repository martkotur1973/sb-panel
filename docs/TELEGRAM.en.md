# Telegram bot for sb-panel

· [Русский](TELEGRAM.md)

The panel sends notifications as your bot: issues, recovery, updates, actions, logins.

The server needs access to `api.telegram.org` (`curl -sI https://api.telegram.org`).

## 1. Create a bot

1. Open [@BotFather](https://t.me/BotFather) in Telegram (official account) → **Start**.
2. Send `/newbot`.
3. Display name, then a Latin username ending in `bot` (e.g. `myserver_mon_bot`).
4. BotFather returns a **token** like `1234567890:AAF…`. Do not publish it. If leaked — `/revoke` in BotFather and put the new token in the panel.

## 2. Where to send (chat_id)

| Target | Steps |
|---|---|
| **Private chat** | open the bot → **Start** or any message |
| **Group** | add the bot → in the group `/start@bot_username` |
| **Forum topic** | same, but send the command **inside the topic** |
| **Channel** | bot as channel admin with post rights; any channel post. chat_id: `@name` or `-100…` |

Group admin rights for the bot are usually not required.

## 3. Configure the panel

⚙ Settings → Telegram notifications:

1. Paste the **token** → **Save**.
2. **🔎 Find chat_id** — shows who messaged the bot (private / group / topic).
3. Enter the **chat_id** (for a topic, also set “Topic / thread id”).
4. Enable **Send notifications** and the events you want → **Save**.
5. **✉ Test** — you should get a message with the panel title.

Events: issues · recovery · updates · actions · logins/lockouts. Messages within 3 s are merged; if Telegram is down, retries for up to 30 minutes.

Token and chat_id can also be set during `install.sh` (`SBM_TELEGRAM_TOKEN` / `SBM_TELEGRAM_CHAT_ID`).

## 4. Errors

| Message | What to do |
|---|---|
| `HTTP 401` | wrong token |
| `HTTP 400: chat not found` | wrong chat_id or nobody has written to the bot yet |
| `HTTP 403: bot was blocked` / `not a member` | unblock / re-add the bot |
| `HTTP 400: message thread not found` | wrong topic id — clear the field or find the topic again |
| `HTTP 409` on “Find chat_id” | webhook is set — use a **separate** bot for the panel |
| “Nobody has written to the bot yet” | message the bot and try again (getUpdates history ~24 h) |
| Test OK but no messages | “Send notifications” and event checkboxes enabled? |

## 5. Security

- Dedicated bot for this panel only.
- Token lives in `/etc/sb-panel/config.json` (mode 600) — do not commit it.
- Group/channel chat_id is not secret; the token is.
