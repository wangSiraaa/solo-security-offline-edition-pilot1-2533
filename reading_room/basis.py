"""Verifiable route-basis documents (the reader-side hand-off to the desk).

The reading room already signs guidance from delivered evidence
(:mod:`reading_room.routing`).  The on-site service desk / arrival console is a
*separate* operating system that must not trust a printed paper or a口头
description: it consumes a **route basis** produced here that records, for one
sealed map version,

* the directions actually supported by the delivered map/text/common
  illustration (the embedded passage graph),
* the audience each certificate applies to (``general`` vs ``step_free`` --
  wheelchair / mobility-impaired visitors),
* the version identity (issue, map asset sha256, map variant, content-addressed
  ``basis_id`` and a whole-document checksum), and
* one signed route certificate per letter / activity / mode, with the exact
  source documents the route was planned from.

The document is self-verifying: :func:`verify_basis` recomputes the checksum
and re-runs the same Dijkstra planning over the embedded graph, so a console can
reject a tampered or stale basis without reopening the sealed edition.

The basis is a data contract only: this module never opens a network connection.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from . import reader, routing
from .edition import Edition, SealedLetter
from .wire import RouteDescription

BASIS_FORMAT = "route-basis/1"

#: Audience tags written into certificates.  ``step_free`` is the group the
#: task calls 行动不便的来客 (wheelchair / mobility-impaired); ``general`` may
#: use any evidenced passage, including stair shortcuts.
AUDIENCE_GENERAL = "general"
AUDIENCE_STEP_FREE = "step_free"

AUDIENCE_LABELS = {
    AUDIENCE_GENERAL: "通用人群（可使用任何有依据通道，含楼梯近路）",
    AUDIENCE_STEP_FREE: "行动不便/轮椅人群（全程无阶，楼梯边已剔除）",
}

#: Profile (visitor intake vocabulary) -> routing mode / audience.
PROFILE_MODE = {
    "ambulatory": routing.STANDARD,
    "standard": routing.STANDARD,
    "rollator": routing.STEP_FREE,
    "wheelchair": routing.STEP_FREE,
    "assisted": routing.STEP_FREE,
}


class BasisError(ValueError):
    """Raised when a route basis is malformed, tampered or not reproducible."""


# ---------------------------------------------------------------------------
# Canonical serialisation / checksums
# ---------------------------------------------------------------------------

def canonical_bytes(payload: dict) -> bytes:
    """Deterministic JSON bytes used for checksums and content ids."""
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def document_checksum(doc: dict) -> str:
    """Checksum of every field except the trailing ``checksum`` field."""
    body = {k: v for k, v in doc.items() if k != "checksum"}
    return "sha256:" + sha256_hex(canonical_bytes(body))


# ---------------------------------------------------------------------------
# Building a basis from a sealed edition
# ---------------------------------------------------------------------------

def _edge_dict(e) -> dict:
    return {
        "u": e.u,
        "v": e.v,
        "access": e.access,
        "weight": e.weight,
        "one_way": e.one_way,
        "note": e.note,
        "step_free": not e.is_stairs,
    }


def _route_snapshot(route: routing.Route) -> dict:
    return {
        "start": route.start,
        "goal": route.goal,
        "mode": route.mode,
        "cost": route.total_weight,
        "has_stairs": route.has_stairs,
        "sources": list(route.sources),
        "nodes": [route.start] + [s.edge.v for s in route.steps],
        "pairs": [[s.edge.u, s.edge.v] for s in route.steps],
        "edges": [
            {**_edge_dict(s.edge), "source": s.source,
             "source_label": s.label}
            for s in route.steps
        ],
        "directions_text": route.describe(),
    }


def _doc_entry(doc_id: str, source: str, scope: str,
               desc: RouteDescription) -> dict:
    return {
        "doc_id": doc_id,
        "source": source,
        "source_label": routing.SOURCE_LABELS.get(source, source),
        "scope": scope,
        "label": desc.label or source,
        "notes": list(desc.notes),
        "edges": [_edge_dict(e) for e in desc.edges],
    }


@dataclass
class BasisBuildResult:
    doc: dict
    path: Path | None = None


def build_route_basis(
    edition: Edition,
    *,
    map_variant: str = "unknown",
    site_id: str | None = None,
    checkpoints: list[str] | None = None,
    issued_by: str = "reading_room.basis",
) -> dict:
    """Compile a sealed edition into a verifiable route-basis document.

    Every letter/event/mode gets an ``auto`` certificate signed from exactly
    the delivered source documents available to that letter.  The document is
    content-addressed: changing any map edge, route or audience flips the
    ``basis_id`` and checksum.
    """
    documents: list[dict] = []
    doc_index: dict[str, dict] = {}
    certificates: list[dict] = []

    def add_doc(doc_id: str, source: str, scope: str,
                desc: RouteDescription) -> str:
        if doc_id in doc_index:
            return doc_id
        entry = _doc_entry(doc_id, source, scope, desc)
        documents.append(entry)
        doc_index[doc_id] = entry
        return doc_id

    # Common (issue-wide) map description is shared by every letter.
    common_desc = RouteDescription.from_dict(
        edition.common_map_description, label=routing.COMMON_MAP
    )
    common_doc_id = "__issue__:common_map"
    if common_desc is not None:
        add_doc(common_doc_id, routing.COMMON_MAP, "__issue__", common_desc)

    map_identity: dict = {
        "issue": edition.issue,
        "edition_id": edition.edition_id,
        "sealed_at": edition.sealed_at,
        "map_variant": map_variant,
        "letter_map_ref": None,
    }

    for letter in edition.letters:
        sources = reader.sources_for_letter(edition, letter)
        doc_ids: list[str] = []
        for source, desc in sources:
            if source == routing.COMMON_MAP:
                doc_id = common_doc_id
            else:
                doc_id = f"{letter.letter_id}:{source}"
                add_doc(doc_id, source, letter.letter_id, desc)
            doc_ids.append(doc_id)

        if letter.letter_map is not None:
            map_asset = edition.assets.get(letter.letter_map.get("key", ""))
            if map_asset is not None and map_identity["letter_map_ref"] is None:
                map_identity["letter_map_ref"] = {
                    "letter_id": letter.letter_id,
                    "asset_key": map_asset.key,
                    "asset_id": map_asset.asset_id,
                    "sha256": map_asset.sha256,
                    "original_url": map_asset.original_url,
                    "alt": map_asset.alt,
                    "provenance": map_asset.provenance,
                }

        for ev in letter.events:
            for mode in routing.MODES:
                route = reader.plan(
                    edition, letter, ev["event_number"], mode=mode, basis="auto"
                )
                audience = (
                    AUDIENCE_STEP_FREE if mode == routing.STEP_FREE
                    else AUDIENCE_GENERAL
                )
                cert = {
                    "cert_id": (
                        f"CERT-{letter.letter_id}-{ev['event_number']}-{mode}-auto"
                    ),
                    "letter_id": letter.letter_id,
                    "subscriber": letter.subscriber,
                    "event_number": ev["event_number"],
                    "event_title": ev.get("title", ""),
                    "event_note": ev.get("note", ""),
                    "audience": audience,
                    "audience_label": AUDIENCE_LABELS[audience],
                    "mode": mode,
                    "arrival_gate": letter.arrival_gate,
                    "venue_node": ev["venue_node"],
                    "source_docs": list(doc_ids),
                    "priorities": dict(reader.PRIORITY),
                    "route": _route_snapshot(route),
                }
                certificates.append(cert)

    core = {
        "format": BASIS_FORMAT,
        "site_id": site_id or edition.issue,
        "issued_by": issued_by,
        "map_identity": map_identity,
        "node_labels": dict(edition.node_labels),
        "route_priorities": dict(reader.PRIORITY),
        "checkpoints": list(checkpoints or []),
        "audiences": list(AUDIENCE_LABELS.keys()),
        "documents": documents,
        "certificates": certificates,
    }
    # Content id over the route content itself (independent of the envelope).
    content_hash = "sha256:" + sha256_hex(canonical_bytes(core))
    basis_id = f"RB-{edition.issue}-{map_variant}-{content_hash[7:19]}"
    doc = {
        **core,
        "basis_id": basis_id,
        "version": f"{edition.issue}@{map_variant}",
    }
    # Whole-document checksum over every field except the checksum itself.
    doc["checksum"] = document_checksum(doc)
    return doc


def write_basis(doc: dict, path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def load_basis(path) -> dict:
    path = Path(path)
    with open(path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    verify_basis(doc)
    return doc


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def _descriptions_for_cert(doc: dict, cert: dict) -> list[tuple[str, RouteDescription]]:
    by_id = {d["doc_id"]: d for d in doc["documents"]}
    out: list[tuple[str, RouteDescription]] = []
    for doc_id in cert["source_docs"]:
        entry = by_id.get(doc_id)
        if entry is None:
            raise BasisError(
                f"cert {cert['cert_id']} references missing document {doc_id!r}"
            )
        desc = RouteDescription.from_dict(
            {"edges": entry["edges"], "notes": entry.get("notes", []),
             "label": entry.get("label", "")},
            label=entry["source"],
        )
        out.append((entry["source"], desc))
    return out


def verify_basis(doc: dict, *, replan: bool = True) -> dict:
    """Validate a basis document.

    Returns a small report dict; raises :class:`BasisError` on any problem.
    """
    if not isinstance(doc, dict):
        raise BasisError("basis document must be an object")
    if doc.get("format") != BASIS_FORMAT:
        raise BasisError(f"unsupported basis format {doc.get('format')!r}")

    stored = doc.get("checksum")
    if not stored or not str(stored).startswith("sha256:"):
        raise BasisError("basis has no sha256 checksum")
    recomputed = document_checksum(doc)
    if recomputed != stored:
        raise BasisError(
            "basis checksum mismatch: document was tampered or truncated "
            f"(stored {stored[:19]}..., recomputed {recomputed[:19]}...)"
        )

    certs = doc.get("certificates")
    if not isinstance(certs, list) or not certs:
        raise BasisError("basis contains no route certificates")

    errors: list[str] = []
    for cert in certs:
        cid = cert.get("cert_id", "?")
        route = cert.get("route") or {}
        if route.get("has_stairs") and cert.get("mode") == routing.STEP_FREE:
            errors.append(f"{cid}: step_free certificate contains stairs")
        if replan:
            try:
                descriptions = _descriptions_for_cert(doc, cert)
                planned = routing.plan_route(
                    descriptions,
                    cert["start"] if "start" in cert else cert["arrival_gate"],
                    cert["goal"] if "goal" in cert else cert["venue_node"],
                    mode=cert["mode"],
                    labels=doc.get("node_labels", {}),
                    priorities=cert.get("priorities")
                    or doc.get("route_priorities") or {},
                )
            except routing.RouteError as exc:
                errors.append(f"{cid}: embedded graph cannot reproduce route: {exc}")
                continue
            planned_pairs = [[s.edge.u, s.edge.v] for s in planned.steps]
            if planned_pairs != route.get("pairs"):
                errors.append(
                    f"{cid}: route mismatch: certificate {route.get('pairs')} "
                    f"but re-planned {planned_pairs}"
                )
            if bool(planned.has_stairs) != bool(route.get("has_stairs")):
                errors.append(f"{cid}: stairs flag does not match re-plan")

    if errors:
        raise BasisError("; ".join(errors))

    return {
        "ok": True,
        "basis_id": doc.get("basis_id"),
        "version": doc.get("version"),
        "checksum": stored,
        "certificates": len(certs),
        "documents": len(doc.get("documents", [])),
    }


def cert_for(doc: dict, letter_id: str, event_number: str, mode: str) -> dict:
    """Look up the certificate a ticket should be served from."""
    for cert in doc.get("certificates", []):
        if (
            cert["letter_id"] == letter_id
            and cert["event_number"] == event_number
            and cert["mode"] == mode
        ):
            return cert
    raise BasisError(
        f"basis {doc.get('basis_id')} has no certificate for "
        f"{letter_id}/{event_number}/{mode}"
    )
