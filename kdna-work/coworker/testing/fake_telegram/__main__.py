"""Standalone FakeTelegram runner — drive a live home against a fake Telegram.

    python -m coworker.testing.fake_telegram --port 8911

Prints the ``TELEGRAM_API_URL`` to export plus curl examples for the control API, then serves
until interrupted. Point a dev server at it by exporting ``TELEGRAM_API_URL`` before starting
``kdna-work-server`` and connecting Telegram with any bot token.
"""

from __future__ import annotations

import argparse

import uvicorn

from .server import FakeTelegram


def main() -> None:
    parser = argparse.ArgumentParser(prog="coworker.testing.fake_telegram")
    parser.add_argument("--port", type=int, default=8911, help="port to bind (default 8911)")
    parser.add_argument("--host", default="127.0.0.1", help="host to bind (default 127.0.0.1)")
    args = parser.parse_args()

    fake = FakeTelegram(host=args.host, port=args.port)
    base = f"http://{args.host}:{args.port}"
    ctl = f"{base}/control"

    print("FakeTelegram — standalone Telegram Bot API test double")
    print(f"  listening on {base}")
    print()
    print("Point the app at it:")
    print(f"  export TELEGRAM_API_URL={base}/bot")
    print("  # then start kdna-work-server and connect Telegram with any bot token")
    print()
    print("Drive scenarios via the control API:")
    print(
        f"  curl -X POST {ctl}/inbound -H 'content-type: application/json' \\\n"
        '       -d \'{"chat_id":"555","user_id":"777","name":"Alice","text":"hello"}\''
    )
    print(f"  curl {ctl}/outbound   # inspect recorded sendMessage calls")
    print(f"  curl {ctl}/calls      # every Bot API method, in order")
    print(f"  curl -X POST {ctl}/reset")
    print()

    uvicorn.run(fake.app, host=args.host, port=args.port, log_level="info", lifespan="off")


if __name__ == "__main__":
    main()
