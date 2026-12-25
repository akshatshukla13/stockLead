"""Connects your own Telegram bot, so alerts reach your phone. Started by setup-telegram.cmd.

The token stays on this PC, in the .env file of the data folder. It is never printed or logged.
"""

import re
import secrets
import time
from pathlib import Path

import httpx
from dotenv import set_key

TOKEN = re.compile(r"\d{6,}:[\w-]{30,}")
WAIT_SECONDS = 300
RUNNING = "telegram-setup"  # this file exists while the setup waits for the code


class SetupError(Exception):
    pass


class Busy(SetupError):
    pass


def setup_running(home: Path) -> bool:
    """The recorder also reads the bot's messages. It stops while the setup runs, or it could take the code."""
    try:
        return time.time() - (home / RUNNING).stat().st_mtime < WAIT_SECONDS + 60  # a closed window leaves the file behind
    except OSError:
        return False


def _call(client: httpx.Client, token: str, method: str, **values):
    try:
        reply = client.post(f"https://api.telegram.org/bot{token}/{method}", json=values)
        answer = reply.json()
    except (httpx.HTTPError, ValueError) as error:  # the error text can contain the token, so only its kind is shown
        raise SetupError(f"Telegram did not answer ({type(error).__name__}). Check the internet connection and try again.") from None
    if reply.status_code in (401, 404):
        raise SetupError("Telegram does not know this token. Copy it again from BotFather and try once more.")
    if reply.status_code == 409:
        raise Busy("Something else is reading this bot's messages. Close it and try again.")
    if not answer.get("ok"):
        raise SetupError(f"Telegram refused: {str(answer.get('description', 'no reason given')).replace(token, '***')}")
    return answer["result"]


def find_chat(client: httpx.Client, token: str, code: str, clock=time.monotonic) -> int:
    """Wait for the private message with the code. The code makes sure it is you, and not a stranger who found the bot."""
    until, offset = clock() + WAIT_SECONDS, 0
    while clock() < until:
        try:
            updates = _call(client, token, "getUpdates", offset=offset, timeout=20, allowed_updates=["message"])
        except Busy:  # the recorder is just finishing its last look
            time.sleep(2)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            if code in message.get("text", "").split() and message["chat"]["type"] == "private":
                _call(client, token, "getUpdates", offset=offset, timeout=0)  # marks it as read
                return message["chat"]["id"]
    raise SetupError("The code did not arrive within 5 minutes. Start again when you are ready.")


def connect(client: httpx.Client, env: Path, ask=input, say=print, code: str | None = None) -> None:
    say("Connect Telegram, so stockLead can send alerts to your phone.\n")
    say("Step 1. In Telegram, search for @BotFather (it has a blue tick) and send it:  /newbot")
    say("        Choose any name, then a username that ends in 'bot'. BotFather replies with a long token.\n")
    found = TOKEN.search(ask("Step 2. Copy the token, paste it here (right-click pastes) and press Enter: "))
    if not found:
        raise SetupError("That does not look like a token. It looks like 1234567890:AAE... with about 35 letters after the colon.")
    token, code = found.group(), code or str(secrets.randbelow(900_000) + 100_000)
    bot = _call(client, token, "getMe")
    running = env.with_name(RUNNING)
    running.touch()
    try:
        say(f"\nStep 3. In Telegram, open  https://t.me/{bot['username']}  and press Start. Then send it this code:  {code}")
        say("        Waiting for your message...")
        chat = find_chat(client, token, code)
    finally:
        running.unlink(missing_ok=True)
    env.touch()
    set_key(env, "TELEGRAM_BOT_TOKEN", token, quote_mode="never")
    set_key(env, "TELEGRAM_CHAT_ID", str(chat), quote_mode="never")
    _call(client, token, "sendMessage", chat_id=chat, text="stockLead is connected. Alerts about potential buys, bad news and your own shares will arrive here. Send /help to see what you can ask.")
    say("\nDone. A test message is on your phone. You do not need to restart anything.")


def main(env: Path) -> int:
    try:
        with httpx.Client(timeout=40) as client:
            connect(client, env)
        return 0
    except SetupError as error:
        print(f"\n{error}")
    except KeyboardInterrupt:
        print("\nStopped. Nothing was saved.")
    return 1
