#!/usr/bin/env python3
import argparse
import asyncio
import json
import os
import socket
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
HOME_SCRIPTS = Path.home() / ".scripts"
if str(HOME_SCRIPTS) != str(HERE):
    sys.path.insert(0, str(HOME_SCRIPTS))

from telegram_secrets import chatid, token

API = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")


def send_text(text):
    data = urllib.parse.urlencode({"chat_id": chatid, "text": text}).encode()
    req = urllib.request.Request(f"{API}/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise SystemExit(f"telegram error: {r.status} {r.read().decode()}")


def load_credentials():
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if api_id and api_hash:
        return int(api_id), api_hash
    for path in (
        Path.home() / ".local/share/telegram-reader/credentials.json",
        HOME_SCRIPTS / "telegram_credentials.json",
    ):
        if path.is_file():
            data = json.loads(path.read_text())
            return int(data["api_id"]), data["api_hash"]
    raise SystemExit("telethon credentials not found (set TELEGRAM_API_ID/TELEGRAM_API_HASH)")


async def send_file(path, caption):
    from telethon import TelegramClient

    api_id, api_hash = load_credentials()
    session_dir = Path.home() / ".local/share/telegram-notify"
    session_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(session_dir, 0o700)
    client = TelegramClient(str(session_dir / "bot"), api_id, api_hash, timeout=60)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            await client.sign_in(bot_token=token)
        await client.send_file(chatid, str(path), caption=caption)
    finally:
        await client.disconnect()
        for session in session_dir.glob("bot.session*"):
            os.chmod(session, 0o600)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("message", nargs="*")
    parser.add_argument("-f", "--file", action="append", default=[], type=Path)
    args = parser.parse_args()
    text = " ".join(args.message).strip()
    if not text and not args.file and not sys.stdin.isatty():
        text = sys.stdin.read().strip()
    if not text and not args.file:
        print(f'usage: {Path(__file__).name} "message" [--file PATH ...]', file=sys.stderr)
        sys.exit(2)
    host = socket.gethostname()
    if text:
        send_text(f"[{host}] {text}")
    for path in args.file:
        if not path.is_file():
            raise SystemExit(f"not a file: {path}")
        asyncio.run(send_file(path, f"[{host}] {path.name}"))


if __name__ == "__main__":
    main()
