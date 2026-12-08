"""Domain records for the on-site service desk registry.

Every record is serialisable to plain JSON so the registry can be persisted as a
snapshot (``state.json``) plus an append-only event log (``events.jsonl``).
The roster rendered for humans is a *view* over these records -- the tickets
themselves are live state machines, not printed rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from reading_room import routing

# ---------------------------------------------------------------------------
# Vocabularies
# ---------------------------------------------------------------------------

#: Visitor profiles -> the routing audience that must be served.
PROFILE_MODE = {
    "ambulatory": routing.STANDARD,   # 普通步行来客
    "wheelchair": routing.STEP_FREE,    # 轮椅使用者（需当班轮椅）
    "rollator": routing.STEP_FREE,      # 助行器使用者
    "assisted": routing.STEP_FREE,      # 轮椅且需护送员协助
}

PROFILE_LABELS = {
    "ambulatory": "普通步行来客",
    "wheelchair": "轮椅使用者",
    "rollator": "助行器使用者",
    "assisted": "轮椅+需护送协助",
}

#: Resource kinds held by the duty console.
RESOURCE_WHEELCHAIR = "wheelchair"
RESOURCE_ROLLATOR = "rollator"
RESOURCE_ESCORT = "escort"
RESOURCE_LABELS = {
    RESOURCE_WHEELCHAIR: "当班轮椅",
    RESOURCE_ROLLATOR: "当班助行器",
    RESOURCE_ESCORT: "当班护送员",
}

#: Profile -> resources that must be assigned before a pass is usable.
PROFILE_RESOURCES: dict[str, list[str]] = {
    "ambulatory": [],
    "wheelchair": [RESOURCE_WHEELCHAIR],
    "rollator": [RESOURCE_ROLLATOR],
    "assisted": [RESOURCE_WHEELCHAIR, RESOURCE_ESCORT],
}

TICKET_INTAKE = "intake"
TICKET_COMMITTED = "committed"     # qualified arrival, guidance promised
TICKET_ACTIVE = "active"           # a real activation + pass exists
TICKET_IN_PROGRESS = "in_progress"  # segmented journey under way
TICKET_WAITING = "waiting"         # valid wait-for-transfer ticket open
TICKET_COMPLETED = "completed"
TICKET_BLOCKED = "blocked"         # genuinely refused, recorded not printed

WAIT_WAITING = "waiting"
WAIT_CALLED = "called"
WAIT_FULFILLED = "fulfilled"
WAIT_CANCELLED = "cancelled"

ACT_ACTIVE = "active"
ACT_COMPLETED = "completed"
ACT_REVOKED = "revoked"

SEG_PENDING = "pending"
SEG_ACTIVE = "active"
SEG_CHECKED_IN = "checked_in"
SEG_COMPLETED = "completed"
SEG_REVOKED = "revoked"

NOTICE_ACTIVE = "active"
NOTICE_RESCINDED = "rescinded"

RES_AVAILABLE = "available"
RES_ASSIGNED = "assigned"
RES_MAINTENANCE = "maintenance"
RES_OFF_DUTY = "off_duty"


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

@dataclass
class Visitor:
    visitor_id: str
    name: str
    profile: str

    @property
    def mode(self) -> str:
        return PROFILE_MODE[self.profile]

    @property
    def audience(self) -> str:
        return routing.STEP_FREE if self.mode == routing.STEP_FREE else "general"

    @property
    def resource_kinds(self) -> list[str]:
        return list(PROFILE_RESOURCES.get(self.profile, []))

    def to_dict(self) -> dict[str, Any]:
        return {
            "visitor_id": self.visitor_id,
            "name": self.name,
            "profile": self.profile,
            "profile_label": PROFILE_LABELS.get(self.profile, self.profile),
            "mode": self.mode,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Visitor":
        return cls(d["visitor_id"], d["name"], d["profile"])


@dataclass
class EdgeRef:
    """A closed passage.  ``scope="both"`` blocks the passage in both
    traversal directions; ``scope="directed"`` blocks only ``u -> v``."""

    u: str
    v: str
    scope: str = "both"
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"u": self.u, "v": self.v, "scope": self.scope,
                "label": self.label}

    @classmethod
    def from_dict(cls, d: dict) -> "EdgeRef":
        return cls(d["u"], d["v"], d.get("scope", "both"), d.get("label", ""))

    def blocks_pair(self, u: str, v: str) -> bool:
        if self.scope == "directed":
            return (self.u, self.v) == (u, v)
        return {self.u, self.v} == {u, v}


@dataclass
class ClosureNotice:
    notice_id: str
    issuer_id: str
    issuer_name: str
    issued_at: str
    shift_id: str
    reason: str
    blocks: list[EdgeRef] = field(default_factory=list)
    segment_labels: list[str] = field(default_factory=list)
    note: str = ""
    status: str = NOTICE_ACTIVE
    rescinded_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "notice_id": self.notice_id,
            "issuer_id": self.issuer_id,
            "issuer_name": self.issuer_name,
            "issued_at": self.issued_at,
            "shift_id": self.shift_id,
            "reason": self.reason,
            "blocks": [b.to_dict() for b in self.blocks],
            "segment_labels": list(self.segment_labels),
            "note": self.note,
            "status": self.status,
            "rescinded_at": self.rescinded_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ClosureNotice":
        return cls(
            notice_id=d["notice_id"], issuer_id=d["issuer_id"],
            issuer_name=d.get("issuer_name", ""), issued_at=d["issued_at"],
            shift_id=d["shift_id"], reason=d.get("reason", ""),
            blocks=[EdgeRef.from_dict(b) for b in d.get("blocks", [])],
            segment_labels=list(d.get("segment_labels", [])),
            note=d.get("note", ""), status=d.get("status", NOTICE_ACTIVE),
            rescinded_at=d.get("rescinded_at"),
        )


@dataclass
class AidResource:
    resource_id: str
    kind: str
    label: str
    shift_id: str
    status: str = RES_AVAILABLE
    assigned_ticket: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id, "kind": self.kind,
            "kind_label": RESOURCE_LABELS.get(self.kind, self.kind),
            "label": self.label, "shift_id": self.shift_id,
            "status": self.status, "assigned_ticket": self.assigned_ticket,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "AidResource":
        return cls(d["resource_id"], d["kind"], d["label"], d["shift_id"],
                   d.get("status", RES_AVAILABLE), d.get("assigned_ticket"),
                   d.get("note", ""))


@dataclass
class Shift:
    shift_id: str
    label: str
    starts_at: str
    ends_at: str
    officer_id: str
    officer_name: str
    clerk_id: str
    clerk_name: str
    duty_personnel: list[str] = field(default_factory=list)
    closure_authorities: list[str] = field(default_factory=list)
    review_authorities: list[str] = field(default_factory=list)
    status: str = "active"

    def has_permission(self, actor_id: str, permission: str) -> bool:
        if actor_id not in self.duty_personnel:
            return False
        if permission == "review":
            return actor_id in self.review_authorities
        if permission == "closure":
            return actor_id in self.closure_authorities
        if permission in ("intake", "activate", "handover"):
            return actor_id == self.officer_id or actor_id == self.clerk_id \
                or actor_id in self.review_authorities
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "shift_id": self.shift_id, "label": self.label,
            "starts_at": self.starts_at, "ends_at": self.ends_at,
            "officer_id": self.officer_id, "officer_name": self.officer_name,
            "clerk_id": self.clerk_id, "clerk_name": self.clerk_name,
            "duty_personnel": list(self.duty_personnel),
            "closure_authorities": list(self.closure_authorities),
            "review_authorities": list(self.review_authorities),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Shift":
        return cls(
            d["shift_id"], d["label"], d["starts_at"], d["ends_at"],
            d["officer_id"], d["officer_name"], d["clerk_id"],
            d["clerk_name"], list(d.get("duty_personnel", [])),
            list(d.get("closure_authorities", [])),
            list(d.get("review_authorities", [])),
            d.get("status", "active"),
        )


@dataclass
class WaitOrder:
    wait_id: str
    ticket_id: str
    opened_at: str
    reason: str
    needed_kinds: list[str]
    queue_seq: int
    status: str = WAIT_WAITING
    called_at: str | None = None
    fulfilled_at: str | None = None
    activation_id: str | None = None
    wait_minutes: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "wait_id": self.wait_id, "ticket_id": self.ticket_id,
            "opened_at": self.opened_at, "reason": self.reason,
            "needed_kinds": list(self.needed_kinds),
            "queue_seq": self.queue_seq, "status": self.status,
            "called_at": self.called_at, "fulfilled_at": self.fulfilled_at,
            "activation_id": self.activation_id,
            "wait_minutes": self.wait_minutes,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "WaitOrder":
        return cls(
            d["wait_id"], d["ticket_id"], d["opened_at"], d["reason"],
            list(d.get("needed_kinds", [])), d["queue_seq"],
            d.get("status", WAIT_WAITING), d.get("called_at"),
            d.get("fulfilled_at"), d.get("activation_id"),
            d.get("wait_minutes"),
        )


@dataclass
class SegmentActivation:
    segment_id: str
    seq: int
    label: str
    pair: list[str]
    edge: dict[str, Any]
    token: str
    status: str = SEG_PENDING
    activated_at: str | None = None
    checked_in_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id, "seq": self.seq,
            "label": self.label, "pair": list(self.pair),
            "edge": dict(self.edge), "token": self.token,
            "status": self.status, "activated_at": self.activated_at,
            "checked_in_at": self.checked_in_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SegmentActivation":
        return cls(
            d["segment_id"], d["seq"], d["label"], list(d["pair"]),
            dict(d["edge"]), d["token"], d.get("status", SEG_PENDING),
            d.get("activated_at"), d.get("checked_in_at"),
        )


@dataclass
class Activation:
    activation_id: str
    ticket_id: str
    basis_id: str
    cert_id: str
    method: str  # whole | segmented | walkthrough
    created_at: str
    created_by: str
    route: dict[str, Any]
    token: str
    status: str = ACT_ACTIVE
    segments: list[SegmentActivation] = field(default_factory=list)
    resource_ids: list[str] = field(default_factory=list)
    walkthrough_id: str | None = None
    supersedes: str | None = None
    revoke_reason: str | None = None
    revoked_at: str | None = None
    completed_at: str | None = None
    pass_text: str = ""
    pass_html: str = ""

    @property
    def pairs(self) -> list[list[str]]:
        return self.route.get("pairs", [])

    def to_dict(self) -> dict[str, Any]:
        return {
            "activation_id": self.activation_id,
            "ticket_id": self.ticket_id,
            "basis_id": self.basis_id,
            "cert_id": self.cert_id,
            "method": self.method,
            "created_at": self.created_at,
            "created_by": self.created_by,
            "route": self.route,
            "token": self.token,
            "status": self.status,
            "segments": [s.to_dict() for s in self.segments],
            "resource_ids": list(self.resource_ids),
            "walkthrough_id": self.walkthrough_id,
            "supersedes": self.supersedes,
            "revoke_reason": self.revoke_reason,
            "revoked_at": self.revoked_at,
            "completed_at": self.completed_at,
            "pass_text": self.pass_text,
            "pass_html": self.pass_html,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Activation":
        return cls(
            d["activation_id"], d["ticket_id"], d["basis_id"], d["cert_id"],
            d["method"], d["created_at"], d["created_by"], dict(d["route"]),
            d["token"], d.get("status", ACT_ACTIVE),
            [SegmentActivation.from_dict(s) for s in d.get("segments", [])],
            list(d.get("resource_ids", [])), d.get("walkthrough_id"),
            d.get("supersedes"), d.get("revoke_reason"),
            d.get("revoked_at"), d.get("completed_at"),
            d.get("pass_text", ""), d.get("pass_html", ""),
        )


@dataclass
class Walkthrough:
    walkthrough_id: str
    ticket_id: str | None
    shift_id: str
    reviewer_id: str
    reviewer_name: str
    at: str
    participants: list[str]
    inspected_pairs: list[list[str]]
    conclusion: str  # certify | not_certified
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "walkthrough_id": self.walkthrough_id,
            "ticket_id": self.ticket_id, "shift_id": self.shift_id,
            "reviewer_id": self.reviewer_id, "reviewer_name": self.reviewer_name,
            "at": self.at, "participants": list(self.participants),
            "inspected_pairs": [list(p) for p in self.inspected_pairs],
            "conclusion": self.conclusion, "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Walkthrough":
        return cls(
            d["walkthrough_id"], d.get("ticket_id"), d["shift_id"],
            d["reviewer_id"], d.get("reviewer_name", ""), d["at"],
            list(d.get("participants", [])),
            [list(p) for p in d.get("inspected_pairs", [])],
            d["conclusion"], d.get("note", ""),
        )


@dataclass
class Ticket:
    ticket_id: str
    visitor: Visitor
    letter_id: str
    event_number: str
    created_at: str
    created_by: str
    status: str = TICKET_INTAKE
    block_reason: str | None = None
    paper_ref: dict[str, Any] | None = None
    wait: WaitOrder | None = None
    activation_ids: list[str] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def add_history(self, at: str, actor: str, action: str,
                    detail: dict[str, Any] | None = None) -> None:
        self.history.append({
            "at": at, "actor": actor, "action": action,
            "detail": detail or {},
        })

    @property
    def mode(self) -> str:
        return self.visitor.mode

    def current_activation(self, activations: dict[str, Activation]
                            ) -> Activation | None:
        for aid in reversed(self.activation_ids):
            act = activations.get(aid)
            if act is not None and act.status == ACT_ACTIVE:
                return act
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "visitor": self.visitor.to_dict(),
            "letter_id": self.letter_id,
            "event_number": self.event_number,
            "created_at": self.created_at,
            "created_by": self.created_by,
            "status": self.status,
            "block_reason": self.block_reason,
            "paper_ref": self.paper_ref,
            "wait": self.wait.to_dict() if self.wait else None,
            "activation_ids": list(self.activation_ids),
            "history": list(self.history),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Ticket":
        return cls(
            ticket_id=d["ticket_id"], visitor=Visitor.from_dict(d["visitor"]),
            letter_id=d["letter_id"], event_number=d["event_number"],
            created_at=d["created_at"], created_by=d["created_by"],
            status=d.get("status", TICKET_INTAKE),
            block_reason=d.get("block_reason"),
            paper_ref=d.get("paper_ref"),
            wait=WaitOrder.from_dict(d["wait"]) if d.get("wait") else None,
            activation_ids=list(d.get("activation_ids", [])),
            history=list(d.get("history", [])),
            note=d.get("note", ""),
        )
