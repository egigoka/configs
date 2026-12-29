#!/usr/bin/env python3
import argparse
import os
import socket
import sys
import urllib.parse
import urllib.request
import uuid
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlparse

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


def send_file(path, caption):
    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chatid}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="document"; filename="{path.name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    total = len(head) + path.stat().st_size + len(tail)
    url = urlparse(API)
    conn_cls = HTTPSConnection if url.scheme == "https" else HTTPConnection
    conn = conn_cls(url.hostname, url.port, timeout=600)
    try:
        conn.putrequest("POST", f"{url.path}/bot{token}/sendDocument")
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(total))
        conn.endheaders()
        conn.send(head)
        with path.open("rb") as src:
            while chunk := src.read(1024 * 1024):
                conn.send(chunk)
        conn.send(tail)
        resp = conn.getresponse()
        body = resp.read().decode(errors="replace")
        if resp.status != 200:
            raise SystemExit(f"telegram error: {resp.status} {body}")
    finally:
        conn.close()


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
        send_file(path, f"[{host}] {path.name}")


if __name__ == "__main__":
    main()
