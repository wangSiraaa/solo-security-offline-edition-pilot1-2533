"""Operational planning over a verified basis with live closure notices.

The basis says what the *map version* supports; the console layer additionally
subtracts the passages a duty closure notice has actually closed.  Two
step-free handling policies are provided for a closure that arrives after a
visitor has already set out:

* ``segmented``   -- activate one segment per confirmed-open passage (or
  checkpoint chunk); each segment is a real, separately tokenised activation
  that is enabled and checked in as the visitor reaches it.  No whole-site
  walk-through is required; every segment is backed by the basis graph plus the
  absence of a blocking notice.
* ``walkthrough`` -- on-site personnel walk the affected continuation and the
  duty review authority records a :class:`Walkthrough`; only then is the whole
  alternative arrangement activated as one certified segment.

Both policies only ever return step-free routes for step_free audiences
(stair edges are dropped by the planner itself).
"""

from __future__ import annotations

from dataclasses import dataclass

from reading_room import routing
from reading_room.basis import _descriptions_for_cert  # reused contract mapping
from reading_room.wire import Edge, RouteDescription

from .model import ClosureNotice

POLICY_WHOLE = "whole"
POLICY_SEGMENTED = "segmented"
POLICY_WALKTHROUGH = "walkthrough"
POLICIES = (POLICY_WHOLE, POLICY_SEGMENTED, POLICY_WALKTHROUGH)


class PolicyError(RuntimeError):
    pass


def active_notices(notices: list[ClosureNotice]) -> list[ClosureNotice]:
    return [n for n in notices if n.status == "active"]


def edge_is_blocked(u: str, v: str, one_way: bool,
                    notices: list[ClosureNotice]) -> bool:
    """Return True if the directed traversal ``u -> v`` is closed.

    A closure ref with ``scope='both'`` closes the passage regardless of the
    edge's own direction; ``scope='directed'`` closes exactly one ordering.
    """
    for notice in notices:
        if notice.status != "active":
            continue
        for ref in notice.blocks:
            if ref.blocks_pair(u, v):
                return True
    return False


def filter_descriptions(
    doc: dict, cert: dict, notices: list[ClosureNotice]
) -> list[tuple[str, RouteDescription]]:
    """Rebuild the cert's source graph with closure-blocked edges removed."""
    kept: list[tuple[str, RouteDescription]] = []
    for source, desc in _descriptions_for_cert(doc, cert):
        edges = [
            e for e in desc.edges
            if not edge_is_blocked(e.u, e.v, e.one_way, notices)
        ]
        kept.append((source, RouteDescription(
            edges=edges, notes=list(desc.notes), label=desc.label)))
    return kept


@dataclass
class PlannedRoute:
    route: routing.Route
    blocked_pairs: list[list[str]]


def plan_with_closures(
    doc: dict, cert: dict, notices: list[ClosureNotice]
) -> routing.Route | None:
    """Plan the cert's audience route under current closures.

    Returns ``None`` when no evidenced route survives (the caller then opens a
    wait/escort ticket or records a block -- it must never invent a passage).
    """
    descriptions = filter_descriptions(doc, cert, notices)
    try:
        return routing.plan_route(
            descriptions,
            cert["arrival_gate"],
            cert["venue_node"],
            mode=cert["mode"],
            labels=doc.get("node_labels", {}),
            priorities=cert.get("priorities") or doc.get("route_priorities") or {},
        )
    except routing.RouteError:
        return None


def blocked_pairs_in_cert(cert: dict, notices: list[ClosureNotice]) -> list[list[str]]:
    """Which pairs of the certified (map-supported) route are now closed."""
    out = []
    for pair in cert.get("route", {}).get("pairs", []):
        u, v = pair
        # The certified pair follows the planner's legal direction.  For an
        # undirected passage the stored pair is one ordering; a both-scope
        # closure matches via endpoint set.
        if edge_is_blocked(u, v, False, notices):
            out.append([u, v])
    return out


def segment_specs(route: routing.Route) -> list[dict]:
    """Split a planned route into one activation segment per passage."""
    specs = []
    for i, step in enumerate(route.steps, 1):
        e = step.edge
        kind = "楼梯" if e.is_stairs else {
            "corridor": "走廊", "ramp": "坡道", "lift": "电梯",
            "level": "平层",
        }.get(e.access, e.access)
        label = f"{route.node_label(e.u)} → {route.node_label(e.v)}（{kind}）"
        specs.append({
            "seq": i,
            "label": label,
            "pair": [e.u, e.v],
            "edge": {
                "u": e.u, "v": e.v, "access": e.access, "weight": e.weight,
                "one_way": e.one_way, "note": e.note,
                "step_free": not e.is_stairs, "source": step.source,
            },
        })
    return specs


def route_still_activated(act_route: dict, doc: dict, cert: dict,
                          notices: list[ClosureNotice]) -> tuple[bool, list[str]]:
    """Check an existing activation against the *current* basis + notices.

    Every activated directed pair must still be present in the current
    certificate's embedded graph in the same direction and must not be closed.
    Returns ``(still_valid, reasons)``.
    """
    reasons: list[str] = []
    # The activation may use any edge from the cert's source documents, so
    # build the legal directed edge set from those documents.
    legal: set[tuple[str, str]] = set()
    for _source, desc in _descriptions_for_cert(doc, cert):
        for e in desc.edges:
            legal.add((e.u, e.v))
            if not e.one_way:
                legal.add((e.v, e.u))
    for pair in act_route.get("pairs", []):
        u, v = pair
        if (u, v) not in legal:
            reasons.append(f"activated segment {u}→{v} is not supported by "
                            f"the current basis version")
            continue
        if edge_is_blocked(u, v, False, notices):
            reasons.append(f"activated segment {u}→{v} is closed by a duty notice")
    return (not reasons, reasons)
