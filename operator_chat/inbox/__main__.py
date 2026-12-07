"""python -m inbox [--host 127.0.0.1] [--port 18090]
   python -m inbox learn [--days 14] [--to-phrases] [--add-rules]   (see inbox/learn.py)
   python -m inbox mcp                                               (MCP server for Qwen, see inbox/mcp.py)"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .apartments import Apartments
from .avito import AvitoClient, AvitoPoller, load_env, poll_seconds
from .config import ROOT, Config
from .connectors import TelegramPoller
from .engine import Engine, TimerRunner
from .server import serve
from .store import Bus, Store


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["mcp"]:                       # MCP server for Qwen: apartments and the API (see inbox/mcp.py)
        from .mcp import main as mcp_main
        return mcp_main()
    if argv[:1] == ["learn"]:
        from .learn import main as learn_main
        return learn_main(argv[1:])
    ap = argparse.ArgumentParser(prog="inbox", description="Operator inbox: guests from all messengers in one chat window")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18090)
    ap.add_argument("--data", default=str(ROOT / "data"), help="folder for the database and photos")
    args = ap.parse_args(argv)
    load_env(ROOT / ".env")
    # AVITO_DEBUG=1 in .env: print the raw JSON of every /realty/v1/.../bookings answer to the console
    logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s", level=logging.INFO)
    if os.environ.get("AVITO_DEBUG", "").strip().lower() in ("1", "true", "yes"):
        logging.getLogger("inbox.avito").setLevel(logging.DEBUG)

    from workflow_builder.llm import ChatClient, LLMConfig   # importable once engine.py added the studio folder

    data = Path(args.data)
    config = Config()
    if not config.path.is_file():
        config.update({})                                   # write config.json with the defaults
    store, bus = Store(data / "inbox.db"), Bus()
    llm, vision = ChatClient(), ChatClient(LLMConfig.from_env(vision=True))
    avito = AvitoClient.from_env()
    engine = Engine(store, bus, config, data / "media", llm, vision, avito=avito, apartments=Apartments(data))
    TimerRunner(engine).start()
    poller = TelegramPoller(config, engine)
    poller.start()
    avito_poller = None
    if avito:
        avito_poller = AvitoPoller(avito, engine, poll_seconds())
        avito_poller.start()
        print("Avito: keys found in .env, reading chats every", avito_poller.interval, "s")
    else:
        print("Avito: no AVITO_CLIENT_ID / AVITO_CLIENT_SECRET in .env, Avito is off")
    server = serve(engine, args.host, args.port, poller, avito_poller)
    print(f"Model: {llm.config.model} (photos: {vision.config.model}) at {llm.config.base_url}")
    print(f"Scheme: {config.get()['scheme']} from {config.scheme_dir()}")
    print(f"Inbox on http://{args.host}:{server.server_address[1]}/  (no login: keep it on a trusted network)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
