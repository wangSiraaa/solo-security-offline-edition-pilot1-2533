"""JSON-backed live registry for the service desk.

The roster is a *stateful store*: tickets, activations, notices, aid devices,
shifts and walk-throughs are records with transitions, persisted to
``state.json`` after every commit and mirrored by an append-only
``events.jsonl`` audit trail.  A new console process can open the same directory
and continue operating -- shift change is a reload + hand-over, not a reprint.

Nothing here prints a roster and calls it done; :meth:`RegistryStore.roster_rows`
is a read model rebuilt from the current records.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .model import (
    Activation,
    AidResource,
    ClosureNotice,
    Shift,
    Ticket,
    Walkthrough,
)

STATE_FILE = "state.json"
EVENTS_FILE = "events.jsonl"
REGISTRY_FORMAT = "service-desk-registry/1"


class StoreError(RuntimeError):
    pass


class RegistryStore:
    def __init__(self, directory) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.dir / STATE_FILE
        self.events_path = self.dir / EVENTS_FILE
        self.events_path.touch(exist_ok=True)
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        else:
            self.state = {
                "format": REGISTRY_FORMAT,
                "seq": 0,
                "counters": {"ticket": 0, "activation": 0, "segment": 0,
                             "wait": 0, "notice": 0, "resource": 0,
                             "shift": 0, "walkthrough": 0, "pass": 0,
                             "event": 0},
                "current_basis_id": None,
                "basis_index": {},
                "current_shift_id": None,
                "shifts": {},
                "resources": {},
                "notices": {},
                "tickets": {},
                "activations": {},
                "walkthroughs": {},
                "passes": {},
                "decisions": [],
            }
            self.save()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def save(self) -> None:
        """Atomically write the snapshot."""
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.state, fh, ensure_ascii=False, indent=2,
                          sort_keys=False)
                fh.write("\n")
            os.replace(tmp, self.state_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def append_event(self, kind: str, actor: str, at: str,
                     payload: dict[str, Any] | None = None) -> dict:
        self.state["seq"] += 1
        self.state["counters"]["event"] = self.state["seq"]
        event = {
            "seq": self.state["seq"],
            "at": at,
            "actor": actor,
            "kind": kind,
            "payload": payload or {},
        }
        with open(self.events_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        return event

    def commit(self, kind: str, actor: str, at: str,
               payload: dict[str, Any] | None = None) -> dict:
        """Persist state snapshot and append the audit event."""
        event = self.append_event(kind, actor, at, payload)
        self.save()
        return event

    def read_events(self) -> list[dict]:
        events = []
        with open(self.events_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        return events

    # ------------------------------------------------------------------
    # ID allocation
    # ------------------------------------------------------------------
    def next_id(self, kind: str, prefix: str, width: int = 4) -> str:
        counters = self.state["counters"]
        counters[kind] = counters.get(kind, 0) + 1
        return f"{prefix}-{counters[kind]:0{width}d}"

    # ------------------------------------------------------------------
    # Typed record access
    # ------------------------------------------------------------------
    def put_ticket(self, ticket: Ticket) -> None:
        self.state["tickets"][ticket.ticket_id] = ticket.to_dict()

    def get_ticket(self, ticket_id: str) -> Ticket:
        raw = self.state["tickets"].get(ticket_id)
        if raw is None:
            raise StoreError(f"unknown ticket {ticket_id!r}")
        return Ticket.from_dict(raw)

    def tickets(self) -> list[Ticket]:
        return [Ticket.from_dict(d) for d in self.state["tickets"].values()]

    def put_activation(self, act: Activation) -> None:
        self.state["activations"][act.activation_id] = act.to_dict()

    def get_activation(self, aid: str) -> Activation:
        raw = self.state["activations"].get(aid)
        if raw is None:
            raise StoreError(f"unknown activation {aid!r}")
        return Activation.from_dict(raw)

    def activations(self) -> list[Activation]:
        return [Activation.from_dict(d) for d in self.state["activations"].values()]

    def put_notice(self, notice: ClosureNotice) -> None:
        self.state["notices"][notice.notice_id] = notice.to_dict()

    def get_notice(self, nid: str) -> ClosureNotice:
        raw = self.state["notices"].get(nid)
        if raw is None:
            raise StoreError(f"unknown notice {nid!r}")
        return ClosureNotice.from_dict(raw)

    def notices(self, active_only: bool = True) -> list[ClosureNotice]:
        out = [ClosureNotice.from_dict(d)
               for d in self.state["notices"].values()]
        if active_only:
            out = [n for n in out if n.status == "active"]
        return out

    def put_resource(self, res: AidResource) -> None:
        self.state["resources"][res.resource_id] = res.to_dict()

    def get_resource(self, rid: str) -> AidResource:
        raw = self.state["resources"].get(rid)
        if raw is None:
            raise StoreError(f"unknown resource {rid!r}")
        return AidResource.from_dict(raw)

    def resources(self) -> list[AidResource]:
        return [AidResource.from_dict(d)
                for d in self.state["resources"].values()]

    def put_shift(self, shift: Shift) -> None:
        self.state["shifts"][shift.shift_id] = shift.to_dict()

    def current_shift(self) -> Shift | None:
        sid = self.state.get("current_shift_id")
        if not sid:
            return None
        raw = self.state["shifts"].get(sid)
        return Shift.from_dict(raw) if raw else None

    def set_current_shift(self, shift_id: str) -> None:
        self.state["current_shift_id"] = shift_id

    def put_walkthrough(self, wt: Walkthrough) -> None:
        self.state["walkthroughs"][wt.walkthrough_id] = wt.to_dict()

    def walkthroughs(self) -> list[Walkthrough]:
        return [Walkthrough.from_dict(d)
                for d in self.state["walkthroughs"].values()]

    def register_basis(self, doc: dict, path: str) -> None:
        self.state["basis_index"][doc["basis_id"]] = {
            "basis_id": doc["basis_id"],
            "version": doc["version"],
            "checksum": doc["checksum"],
            "map_variant": doc["map_identity"].get("map_variant"),
            "path": str(path),
            "certificates": len(doc.get("certificates", [])),
        }

    def set_current_basis(self, basis_id: str) -> None:
        if basis_id not in self.state["basis_index"]:
            raise StoreError(f"basis {basis_id!r} is not registered")
        self.state["current_basis_id"] = basis_id

    def current_basis_ref(self) -> dict | None:
        bid = self.state.get("current_basis_id")
        return self.state["basis_index"].get(bid) if bid else None

    def add_decision(self, decision: dict) -> None:
        self.state["decisions"].append(decision)

    # ------------------------------------------------------------------
    # Read model: the live roster
    # ------------------------------------------------------------------
    def roster_rows(self) -> list[dict[str, Any]]:
        acts = {a.activation_id: a for a in self.activations()}
        rows = []
        for t in sorted(self.tickets(), key=lambda x: x.ticket_id):
            # The latest activation record is the ticket's final/active fulfilment
            # (older revoked activations stay in the audit history).
            latest = acts.get(t.activation_ids[-1]) if t.activation_ids else None
            rows.append({
                "ticket_id": t.ticket_id,
                "visitor": f"{t.visitor.name}（{t.visitor.visitor_id}）",
                "profile": t.visitor.profile,
                "audience": t.visitor.audience,
                "event": f"{t.letter_id}/{t.event_number}",
                "status": t.status,
                "block_reason": t.block_reason or "",
                "wait": (
                    f"{t.wait.wait_id} {t.wait.status}：{t.wait.reason}"
                    if t.wait else ""
                ),
                "activation": (
                    f"{latest.activation_id} [{latest.method}/{latest.status}] "
                    f"basis={latest.basis_id[:24]}…" if latest else ""
                ),
                "segments_done": (
                    f"{sum(1 for s in latest.segments if s.status in ('checked_in','completed'))}"
                    f"/{len(latest.segments)}" if latest and latest.segments else ""
                ),
                "resources": ",".join(latest.resource_ids) if latest else "",
            })
        return rows

    def roster_markdown(self) -> str:
        rows = self.roster_rows()
        lines = [
            "# 服务台实时名单（由注册表状态生成，非打印件）",
            "",
            f"- 注册表：`{self.dir}`",
            f"- 当前班次：{self.state.get('current_shift_id')}",
            f"- 当前路线依据：{self.state.get('current_basis_id')}",
            f"- 票据 {len(rows)} 张；事件日志 {len(self.read_events())} 条",
            "",
            "| 单号 | 来客 | 人群 | 活动 | 状态 | 等待/拦截原因 | 当前激活 | 分段 | 设备 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            lines.append(
                f"| {r['ticket_id']} | {r['visitor']} | {r['audience']} | "
                f"{r['event']} | {r['status']} | {r['wait'] or r['block_reason']} | "
                f"{r['activation']} | {r['segments_done']} | {r['resources']} |"
            )
        return "\n".join(lines) + "\n"
