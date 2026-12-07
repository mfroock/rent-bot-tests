"""Command line and HTTP service.

    python -m workflow_builder generate "A small dental clinic ..." -o schemes/dental.json
    python -m workflow_builder validate schemes/dental.json
    python -m workflow_builder mermaid schemes/dental.json
    python -m workflow_builder serve --port 8080 --out-dir schemes
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .generator import Completer, GenerationError, generate
from .llm import ChatClient, LLMConfig, LLMError
from .mermaid import to_mermaid
from .schema import validate
from .server import serve
from .store import SchemeError, load_scheme, save_scheme


def main(argv: list[str] | None = None, client: Completer | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workflow_builder", description="Generate business state machines with the inner Qwen assistant.")
    sub = parser.add_subparsers(dest="command", required=True)

    g = sub.add_parser("generate", help="describe a business, get a scheme file")
    g.add_argument("prompt", nargs="?", help="business description (or use --prompt-file)")
    g.add_argument("--prompt-file", help="read the description from a text file")
    g.add_argument("-o", "--output", default="scheme.json", help="where to save the scheme (default: scheme.json)")
    g.add_argument("--mermaid", metavar="PATH", help="also save a Mermaid diagram")
    g.add_argument("--max-repairs", type=int, default=3, help="how many times to send validation errors back to the assistant")

    v = sub.add_parser("validate", help="check a scheme file")
    v.add_argument("path")

    t = sub.add_parser("test", help="walk through every scenario of a scheme file and report what is broken")
    t.add_argument("path")

    ct = sub.add_parser("chattest", help="real-sounding guests chat with the bot; failures go to a .txt report")
    ct.add_argument("path")
    ct.add_argument("-o", "--output", help="report file (default: chat_test_reports/chat_test_<date>.txt)")
    ct.add_argument("--rounds", type=int, default=3, help="how many times to play every chat with other messages (default 3)")
    ct.add_argument("--seed", type=int, default=1, help="change it to get other messages (default 1)")
    ct.add_argument("--phrases", help="file with guest messages (default: guest_phrases.json)")
    ct.add_argument("--ai", choices=["off", "help", "check"], default="off", help="let the AI (Qwen) help the bot, as in the inbox")
    ct.add_argument("--ai-guest", action="store_true", help="the AI (Qwen) writes as the guest")
    ct.add_argument("--typos", action="store_true", help="half of the guest messages get a typo")

    m = sub.add_parser("mermaid", help="print a Mermaid diagram of a scheme file")
    m.add_argument("path")
    m.add_argument("-o", "--output")

    s = sub.add_parser("serve", help="run the HTTP service")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--out-dir", default="schemes", help="folder where the editor saves scheme files")
    s.add_argument("--max-repairs", type=int, default=3)

    p = sub.add_parser("mcp", help="run an MCP server (stdio) that exposes a scheme file to an AI")
    p.add_argument("scheme", help="scheme file, for example schemes/apartment_checkin.json")
    p.add_argument("--store", default="cases.json", help="file where case states are kept (default: cases.json)")

    args = parser.parse_args(argv)

    try:
        if args.command == "generate":
            if args.prompt_file:
                prompt = Path(args.prompt_file).read_text(encoding="utf-8")
            elif args.prompt:
                prompt = args.prompt
            else:
                parser.error("give a description or --prompt-file")
            result = generate(prompt, client or ChatClient(), max_repairs=args.max_repairs)
            path = save_scheme(result.scheme, args.output)
            print(f"Saved {path} ({len(result.scheme['states'])} states, {len(result.scheme['transitions'])} transitions, "
                  f"{result.attempts} attempt(s))")
            for w in result.warnings:
                print(f"warning: {w}")
            if args.mermaid:
                Path(args.mermaid).write_text(to_mermaid(result.scheme), encoding="utf-8")
                print(f"Saved {args.mermaid}")
            return 0

        if args.command == "validate":
            try:
                with open(args.path, encoding="utf-8") as fh:
                    res = validate(json.load(fh))
            except json.JSONDecodeError as exc:
                print(f"{args.path} is not valid JSON: {exc}", file=sys.stderr)
                return 1
            for e in res.errors:
                print(f"error: {e}")
            for w in res.warnings:
                print(f"warning: {w}")
            print("valid" if res.ok else "INVALID")
            return 0 if res.ok else 1

        if args.command == "test":
            from .scenarios import format_report, run
            with open(args.path, encoding="utf-8") as fh:
                report = run(json.load(fh))
            print(format_report(report))
            return 0 if report["ok"] else 1

        if args.command == "chattest":
            from . import chat_tester
            with open(args.path, encoding="utf-8") as fh:
                scheme = json.load(fh)
            ai = None if args.ai == "off" else args.ai
            llm = client or (ChatClient() if ai or args.ai_guest else None)
            vision = client or (ChatClient(LLMConfig.from_env(vision=True)) if ai else None)
            report = chat_tester.run(scheme, rounds=max(1, args.rounds), seed=args.seed,
                                     phrases=chat_tester.load_phrases(args.phrases) if args.phrases else None,
                                     ai=ai, client=llm, vision_client=vision,
                                     guest_client=llm if args.ai_guest else None, typos=args.typos)
            path = chat_tester.save_report(report, args.output)
            text = chat_tester.format_report(report)
            print("\n".join(text.split("\nNOTES:")[0].splitlines()[:40]))
            print(f"\nFull notes with the chats and their graphs: {path}")
            return 0 if not report["failures"] else 1

        if args.command == "mermaid":
            text = to_mermaid(load_scheme(args.path))
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
            else:
                print(text, end="")
            return 0

        if args.command == "mcp":
            from .mcp_server import run_stdio
            run_stdio(args.scheme, args.store)
            return 0

        if args.command == "serve":
            llm = client or ChatClient()
            vision = client or ChatClient(LLMConfig.from_env(vision=True))
            server = serve(args.host, args.port, Path(args.out_dir), llm, args.max_repairs, vision)
            from .langgraph_adapter import langgraph_available
            if client is None:
                print(f"Model: {llm.config.model} (vision: {vision.config.model}) at {llm.config.base_url}")
            print("Chat engine: " + ("LangGraph" if langgraph_available() else "built-in (run 'pip install langgraph' to use LangGraph)"))
            print(f"Editor and API on http://{args.host}:{server.server_address[1]}/ (no authentication: keep it on a trusted network)")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            return 0
    except GenerationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        for e in exc.errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    except (LLMError, SchemeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
