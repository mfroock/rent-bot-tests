"""A minimal stand-in for langgraph.graph, used only to test the wiring of langgraph_adapter when the real
library is not installed. It runs nodes in order and merges their returned dicts into the state."""
import sys
import types

START, END = "__start__", "__end__"


class _Compiled:
    def __init__(self, g):
        self.g = g

    def invoke(self, state, config=None):
        state = dict(state)
        node = self.g.edges[START]
        while node != END:
            state.update(self.g.nodes[node](state) or {})
            nxt = self.g.edges.get(node)
            if nxt is None:
                fn, mapping = self.g.cond[node]
                nxt = mapping[fn(state)]
            node = nxt
        return state


class StateGraph:
    def __init__(self, schema):
        self.nodes, self.edges, self.cond = {}, {}, {}

    def add_node(self, name, fn):
        self.nodes[name] = fn

    def add_edge(self, a, b):
        self.edges[a] = b

    def add_conditional_edges(self, a, fn, mapping):
        self.cond[a] = (fn, mapping)

    def compile(self, checkpointer=None):
        return _Compiled(self)


def install():
    pkg, graph = types.ModuleType("langgraph"), types.ModuleType("langgraph.graph")
    graph.StateGraph, graph.START, graph.END = StateGraph, START, END
    pkg.graph = graph
    sys.modules["langgraph"], sys.modules["langgraph.graph"] = pkg, graph


def uninstall():
    sys.modules.pop("langgraph", None)
    sys.modules.pop("langgraph.graph", None)
