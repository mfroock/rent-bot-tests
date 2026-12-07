"""Console chat with the apartment check-in workflow through LangGraph.

    pip install langgraph
    python -m workflow_builder.examples.rent_app_example        (from the folder that contains workflow_builder)

Type guest messages (the bot answers by its rules, Qwen supervises). Lines that start with "!" fire an event directly, e.g.  !booking_ready  or  !payment_confirmed
"""
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver

from workflow_builder import ChatClient, LLMConfig, load_scheme
from workflow_builder.langgraph_adapter import build_graph, send

scheme = load_scheme(Path(__file__).resolve().parent.parent / "templates" / "apartment_checkin.json")
graph = build_graph(scheme, ChatClient(), ChatClient(LLMConfig.from_env(vision=True)), checkpointer=MemorySaver())

if __name__ == "__main__":
    thread = "demo-guest"
    print("Start with  !booking_ready   (Ctrl+C to stop)")
    while True:
        text = input("guest> ").strip()
        if not text:
            continue
        out = send(graph, thread, event=text[1:]) if text.startswith("!") else send(graph, thread, message=text, ai=True)
        print(f"   [{out['session']['state']}] {out['trace']}")
        if out["reply"]:
            print("assistant>", out["reply"])
