"""LangGraph version of the chat engine.   pip install langgraph

    from langgraph.checkpoint.memory import MemorySaver
    from workflow_builder import load_scheme, ChatClient
    from workflow_builder.langgraph_adapter import build_graph, send

    graph = build_graph(load_scheme("schemes/apartment_checkin.json"), ChatClient(), checkpointer=MemorySaver())
    out = send(graph, "chat-42", event="payment_confirmed")            # something your app knows happened
    out = send(graph, "chat-42", message="We arrive at 12", ai=True)   # a customer message, AI supervisor on
    print(out["reply"], out["session"]["state"], out["trace"])

Graph:  START -> prepare -> decide -> transition -> respond -> END
        decide = the bot's rules, then (ai=True) the AI supervisor; an event given by your app skips decide
With a checkpointer the session (state, facts, history) is remembered per thread_id.
"""
from __future__ import annotations

from typing import Any, Optional, TypedDict

from . import chat
from .generator import Completer
from .schema import validate


class TurnState(TypedDict, total=False):
    session: Optional[dict]
    message: Optional[str]
    image: Optional[str]
    event: Optional[str]
    ai: Any
    messages: list
    trace: dict
    reply: Optional[str]


def langgraph_available() -> bool:
    try:
        import langgraph.graph  # noqa: F401
        return True
    except Exception:
        return False


def build_graph(scheme: dict, client: Completer, vision_client: Completer | None = None, checkpointer: Any = None):
    """Compile the per-turn graph for one scheme. Raises ImportError when langgraph is not installed."""
    from langgraph.graph import END, START, StateGraph

    result = validate(scheme)
    if not result.ok:
        raise ValueError("invalid scheme:\n- " + "\n- ".join(result.errors))

    def prepare(state: TurnState) -> dict:
        return chat.prepare_turn(scheme, state.get("session"), state.get("message"), state.get("image"),
                                 state.get("event"), state.get("ai"))

    def decide(state: TurnState) -> dict:
        return chat.decide_step(_copy(state), scheme, client, vision_client)

    def transition(state: TurnState) -> dict:
        return chat.transition_step(_copy(state), scheme)

    def respond(state: TurnState) -> dict:
        return chat.respond_step(_copy(state), scheme, client)

    def after_prepare(state: TurnState) -> str:
        return "transition" if state.get("event") else "decide"

    g = StateGraph(TurnState)
    g.add_node("prepare", prepare)
    g.add_node("decide", decide)
    g.add_node("transition", transition)
    g.add_node("respond", respond)
    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", after_prepare, {"decide": "decide", "transition": "transition"})
    g.add_edge("decide", "transition")
    g.add_edge("transition", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer) if checkpointer is not None else g.compile()


def _copy(state: TurnState) -> dict:
    import copy
    return copy.deepcopy(dict(state))


def send(graph: Any, thread_id: str | None = None, *, message: str | None = None, image: str | None = None,
         event: str | None = None, ai: bool | str = False, session: dict | None = None) -> dict:
    """Run one turn. With a checkpointer pass thread_id and leave session empty; without one pass the session yourself."""
    payload: dict = {"message": message, "image": image, "event": event, "ai": ai, "trace": {}, "reply": None, "messages": []}
    if session is not None:
        payload["session"] = session
    config = {"configurable": {"thread_id": thread_id}} if thread_id is not None else None
    out = graph.invoke(payload, config) if config else graph.invoke(payload)
    return {"session": out["session"], "reply": out.get("reply"), "messages": out.get("messages") or [],
            "trace": out.get("trace") or {}}
