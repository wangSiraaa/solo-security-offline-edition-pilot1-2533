"""The arrival console: the independent operating side of the desk.

The console owns three things the reader side must never own:

1. **duty closure notices** (值班封闭通知) -- site-state changes delivered to
   the console and accepted only from on-duty closure authorities;
2. **on-duty mobility aids** (当班助行设备) -- wheelchairs, rollators and
   escorts with live availability/assignment;
3. **on-site review authority** (现场复核权限) -- the duty officer may certify a
   walk-through whole-segment arrangement.

It *consumes* a verified :mod:`reading_room.basis` document (the reader-side
route evidence with directions / audiences / version) and, per ticket, either

* really creates an :class:`~service_desk.model.Activation` (whole route,
  segmented segments, or walk-through-certified whole route) plus an entrance
  pass, assigning the required aids, or
* opens a valid :class:`~service_desk.model.WaitOrder` (waiting for a device /
  escort / route confirmation) that stays in the persisted roster and is later
  converted into a real activation.

Every transition is committed to the JSON registry + append-only event log, so
the roster is live state and survives a shift change / process restart.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from reading_room import basis as basis_mod
from reading_room.basis import cert_for
from reading_room.routing import RouteError

from . import passes as passes_mod
from .model import (
    ACT_ACTIVE,
    ACT_COMPLETED,
    ACT_REVOKED,
    RES_AVAILABLE,
    RES_ASSIGNED,
    SEG_ACTIVE,
    SEG_COMPLETED,
    SEG_PENDING,
    TICKET_ACTIVE,
    TICKET_BLOCKED,
    TICKET_COMMITTED,
    TICKET_COMPLETED,
    TICKET_IN_PROGRESS,
    TICKET_WAITING,
    Activation,
    AidResource,
    ClosureNotice,
    Shift,
    Ticket,
    Visitor,
    WaitOrder,
    Walkthrough,
    SegmentActivation,
)
from .policy import (
    POLICY_SEGMENTED,
    POLICY_WALKTHROUGH,
    POLICY_WHOLE,
    edge_is_blocked,
    plan_with_closures,
    route_still_activated,
    segment_specs,
)
from .store import RegistryStore


class ConsoleError(RuntimeError):
    pass


class AuthorityError(ConsoleError):
    """An actor lacks the duty permission for the attempted action."""


class ActivationRefused(ConsoleError):
    """A requested activation is not supported by the current basis/closures."""


class ReviewRequiredError(ConsoleError):
    """Walk-through policy needs a certified on-site walk-through first."""


class ScriptedClock:
    """Deterministic clock for the replay/demo and tests."""

    def __init__(self, timestamp: str = "2026-12-08T17:00:00") -> None:
        self.t = timestamp

    def __call__(self) -> str:
        return self.t

    def set(self, timestamp: str) -> "ScriptedClock":
        self.t = timestamp
        return self

    def advance_minutes(self, minutes: int) -> "ScriptedClock":
        dt = datetime.fromisoformat(self.t)
        from datetime import timedelta
        self.t = (dt + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        return self


def _minutes_between(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60.0


class OnSiteConsole:
    def __init__(self, store: RegistryStore, now: Callable[[], str] | None = None,
                 pass_dir=None) -> None:
        self.store = store
        self.now = now or (lambda: datetime.now().isoformat(timespec="seconds"))
        self.pass_dir = pass_dir
        self._doc_cache: dict[str, dict] = {}

    def ts(self, at: str | None = None) -> str:
        return at or self.now()

    # ------------------------------------------------------------------
    # Basis consumption (reader-side evidence -> console)
    # ------------------------------------------------------------------
    def ingest_basis(self, path, *, actor: str = "reading-room-basis",
                     at: str | None = None) -> dict:
        doc = basis_mod.load_basis(path)  # verifies checksum + re-plans
        self._doc_cache[doc["basis_id"]] = doc
        self.store.register_basis(doc, str(path))
        self.store.set_current_basis(doc["basis_id"])
        event = self.store.commit(
            "basis_ingested", actor, self.ts(at),
            {"basis_id": doc["basis_id"], "version": doc["version"],
             "certificates": len(doc["certificates"]),
             "map_variant": doc["map_identity"].get("map_variant")},
        )
        return {"report": basis_mod.verify_basis(doc), "event_seq": event["seq"]}

    def current_doc(self) -> dict:
        ref = self.store.current_basis_ref()
        if ref is None:
            raise ConsoleError("控制台尚未消费任何路线依据（basis）")
        bid = ref["basis_id"]
        if bid not in self._doc_cache:
            self._doc_cache[bid] = basis_mod.load_basis(ref["path"])
        return self._doc_cache[bid]

    def doc_for(self, basis_id: str) -> dict:
        if basis_id not in self._doc_cache:
            ref = self.store.state["basis_index"].get(basis_id)
            if ref is None:
                raise ConsoleError(f"unknown basis {basis_id!r}")
            self._doc_cache[basis_id] = basis_mod.load_basis(ref["path"])
        return self._doc_cache[basis_id]

    # ------------------------------------------------------------------
    # Shifts / duty resources / authority
    # ------------------------------------------------------------------
    def start_shift(self, shift: Shift, resources: list[AidResource],
                    *, actor: str | None = None, at: str | None = None) -> Shift:
        self.store.put_shift(shift)
        for res in resources:
            self.store.put_resource(res)
        self.store.set_current_shift(shift.shift_id)
        self.store.commit(
            "shift_started", actor or shift.officer_id, self.ts(at),
            {"shift_id": shift.shift_id, "officer": shift.officer_id,
             "resources": [r.resource_id for r in resources]},
        )
        return shift

    def handover(self, new_shift: Shift, new_resources: list[AidResource] | None = None,
                 *, actor: str, at: str | None = None) -> dict:
        old = self.store.current_shift()
        if old is None:
            raise AuthorityError("没有进行中的班次，无法换班")
        if actor != old.officer_id and actor not in old.review_authorities:
            self.store.commit("handover_rejected", actor, self.ts(at),
                              {"reason": "not outgoing duty officer"})
            raise AuthorityError(f"{actor} 无权办理 {old.shift_id} 换班")

        old.status = "handed_over"
        self.store.put_shift(old)
        self.store.put_shift(new_shift)
        for res in new_resources or []:
            self.store.put_resource(res)
        self.store.set_current_shift(new_shift.shift_id)

        open_tickets = [
            t.ticket_id for t in self.store.tickets()
            if t.status not in (TICKET_COMPLETED, TICKET_BLOCKED)
        ]
        active_acts = [
            a.activation_id for a in self.store.activations() if a.status == ACT_ACTIVE
        ]
        active_notices = [
            n.notice_id for n in self.store.notices(active_only=True)
        ]
        assigned = [
            r.resource_id for r in self.store.resources()
            if r.status == RES_ASSIGNED
        ]
        snapshot = {
            "from_shift": old.shift_id, "to_shift": new_shift.shift_id,
            "tickets_carried": open_tickets,
            "activations_carried": active_acts,
            "notices_carried": active_notices,
            "devices_assigned_carried": assigned,
            "current_basis_id": self.store.state.get("current_basis_id"),
        }
        self.store.commit("shift_handover", actor, self.ts(at), snapshot)
        return snapshot

    def update_resource(self, resource_id: str, *, status: str | None = None,
                        actor: str, at: str | None = None) -> AidResource:
        shift = self.store.current_shift()
        if shift is None or not shift.has_permission(actor, "activate"):
            raise AuthorityError(f"{actor} 无权变更当班设备 {resource_id}")
        res = self.store.get_resource(resource_id)
        if status is not None:
            res.status = status
            if status != RES_ASSIGNED:
                res.assigned_ticket = None
        self.store.put_resource(res)
        self.store.commit("resource_updated", actor, self.ts(at),
                           {"resource_id": resource_id, "status": res.status})
        return res

    # ------------------------------------------------------------------
    # Closure notices
    # ------------------------------------------------------------------
    def ingest_notice(self, notice: ClosureNotice, *, actor: str | None = None,
                      at: str | None = None) -> ClosureNotice:
        shift = self.store.current_shift()
        actor = actor or notice.issuer_id
        if shift is None:
            raise AuthorityError("控制台没有值班班次，封闭通知无人接收")
        if not shift.has_permission(actor, "closure"):
            self.store.commit(
                "notice_rejected", actor, self.ts(at),
                {"notice_id": notice.notice_id,
                 "reason": f"{actor} 不在 {shift.shift_id} 封闭通知权限内"},
            )
            raise AuthorityError(
                f"封闭通知 {notice.notice_id} 的提交者 {actor} 无值班封闭权限"
            )
        notice.shift_id = shift.shift_id  # received under the current duty shift
        self.store.put_notice(notice)
        self.store.commit(
            "closure_notice_ingested", actor, self.ts(at),
            {"notice_id": notice.notice_id, "reason": notice.reason,
             "blocks": [b.to_dict() for b in notice.blocks],
             "segments": notice.segment_labels},
        )
        return notice

    def rescind_notice(self, notice_id: str, *, actor: str,
                       at: str | None = None) -> ClosureNotice:
        shift = self.store.current_shift()
        if shift is None or not shift.has_permission(actor, "closure"):
            raise AuthorityError(f"{actor} 无权撤销封闭通知 {notice_id}")
        notice = self.store.get_notice(notice_id)
        notice.status = "rescinded"
        notice.rescinded_at = self.ts(at)
        self.store.put_notice(notice)
        self.store.commit("closure_notice_rescinded", actor, notice.rescinded_at,
                          {"notice_id": notice_id})
        return notice

    # ------------------------------------------------------------------
    # On-site review (walk-through authority)
    # ------------------------------------------------------------------
    def submit_walkthrough(self, wt: Walkthrough, *, actor: str | None = None,
                           at: str | None = None) -> Walkthrough:
        shift = self.store.current_shift()
        actor = actor or wt.reviewer_id
        if shift is None or not shift.has_permission(actor, "review"):
            self.store.commit(
                "walkthrough_rejected", actor, self.ts(at),
                {"walkthrough_id": wt.walkthrough_id,
                 "reason": "no on-site review authority"},
            )
            raise AuthorityError(
                f"{actor} 没有现场复核权限，走查结论不能认证整段安排"
            )
        wt.shift_id = shift.shift_id
        wt.reviewer_id = actor
        wt.at = wt.at or self.ts(at)
        self.store.put_walkthrough(wt)
        self.store.commit(
            "walkthrough_certified", actor, wt.at,
            {"walkthrough_id": wt.walkthrough_id, "ticket_id": wt.ticket_id,
             "conclusion": wt.conclusion, "participants": wt.participants,
             "pairs": wt.inspected_pairs},
        )
        return wt

    # ------------------------------------------------------------------
    # Intake
    # ------------------------------------------------------------------
    def intake(self, visitor: Visitor, letter_id: str, event_number: str, *,
               actor: str, paper_ref: dict | None = None,
               note: str = "", at: str | None = None) -> Ticket:
        doc = self.current_doc()
        try:
            cert_for(doc, letter_id, event_number, visitor.mode)
            qualified = True
            block_reason = None
        except basis_mod.BasisError as exc:
            qualified = False
            block_reason = str(exc)

        ticket_id = self.store.next_id("ticket", "T", 4)
        ticket = Ticket(
            ticket_id=ticket_id, visitor=visitor, letter_id=letter_id,
            event_number=event_number, created_at=self.ts(at), created_by=actor,
            status=TICKET_COMMITTED if qualified else TICKET_BLOCKED,
            block_reason=block_reason, paper_ref=paper_ref, note=note,
        )
        ticket.add_history(ticket.created_at, actor, "ticket_intake", {
            "visitor": visitor.to_dict(), "letter": letter_id,
            "event": event_number, "mode": visitor.mode,
            "paper_ref": paper_ref, "qualified": qualified,
        })
        self.store.put_ticket(ticket)
        self.store.commit(
            "ticket_intake" if qualified else "ticket_blocked_at_intake",
            actor, ticket.created_at,
            {"ticket_id": ticket_id, "visitor": visitor.visitor_id,
             "status": ticket.status, "reason": block_reason},
        )
        return ticket

    def visitor_event(self, ticket_id: str, kind: str, *, actor: str,
                      detail: dict | None = None, at: str | None = None) -> Ticket:
        ticket = self.store.get_ticket(ticket_id)
        ts = self.ts(at)
        ticket.add_history(ts, actor, kind, detail or {})
        self.store.put_ticket(ticket)
        self.store.commit(kind, actor, ts,
                           {"ticket_id": ticket_id, **(detail or {})})
        return ticket

    # ------------------------------------------------------------------
    # Resource allocation
    # ------------------------------------------------------------------
    def _resources_for(self, ticket: Ticket, kinds: list[str]
                       ) -> tuple[list[AidResource], list[str]]:
        """Return (assigned-or-reusable resources, missing kinds).

        A device already assigned to *this* ticket is reused across a
        re-activation (a map/closure reassessment must not steal the chair the
        visitor is already using).
        """
        chosen: list[AidResource] = []
        missing: list[str] = []
        all_res = self.store.resources()
        for kind in kinds:
            candidate = None
            for res in all_res:
                if res.kind != kind:
                    continue
                if res.status == RES_AVAILABLE:
                    candidate = res
                    break
                if (res.status == RES_ASSIGNED
                        and res.assigned_ticket == ticket.ticket_id):
                    candidate = res
                    break
            if candidate is None:
                missing.append(kind)
            else:
                chosen.append(candidate)
        return chosen, missing

    def _assign(self, resources: list[AidResource], ticket_id: str,
               at: str, actor: str) -> None:
        for res in resources:
            if res.status == RES_AVAILABLE:
                res.status = RES_ASSIGNED
                res.assigned_ticket = ticket_id
                self.store.put_resource(res)

    def release_ticket_resources(self, ticket_id: str, *, actor: str,
                                 at: str | None = None) -> list[str]:
        released = []
        for res in self.store.resources():
            if res.assigned_ticket == ticket_id and res.status == RES_ASSIGNED:
                res.status = RES_AVAILABLE
                res.assigned_ticket = None
                self.store.put_resource(res)
                released.append(res.resource_id)
        if released:
            self.store.commit("resources_released", actor, self.ts(at),
                              {"ticket_id": ticket_id, "resources": released})
        return released

    # ------------------------------------------------------------------
    # Serving: activate a segment or open a valid wait ticket
    # ------------------------------------------------------------------
    def serve(self, ticket_id: str, *, policy: str = POLICY_WHOLE,
              actor: str | None = None, at: str | None = None,
              walkthrough_id: str | None = None) -> Activation | WaitOrder:
        ticket = self.store.get_ticket(ticket_id)
        actor = actor or ticket.created_by
        ts = self.ts(at)
        if ticket.status == TICKET_BLOCKED:
            raise ConsoleError(f"{ticket_id} 已被真实拦截（{ticket.block_reason}），不能激活")
        if ticket.status == TICKET_COMPLETED:
            cur = ticket.current_activation(
                {a.activation_id: a for a in self.store.activations()})
            if cur is not None:
                return cur

        doc = self.current_doc()
        cert = cert_for(doc, ticket.letter_id, ticket.event_number, ticket.mode)
        notices = self.store.notices(active_only=True)
        route = plan_with_closures(doc, cert, notices)

        # Outcome B: no evidenced passable route right now -> a valid wait
        # ticket (qualified arrivals keep their right to later acceptance).
        if route is None:
            return self._open_wait(
                ticket, reason=f"no_{ticket.mode}_route_under_duty_notices",
                needed_kinds=[], actor=actor, ts=ts)

        # Resource gating: a step-free route on paper is not a usable pass if
        # the duty wheelchair / rollator / escort is unavailable.
        kinds = ticket.visitor.resource_kinds
        resources, missing = self._resources_for(ticket, kinds)
        if missing:
            return self._open_wait(
                ticket,
                reason="resource_unavailable:" + ",".join(missing),
                needed_kinds=missing, actor=actor, ts=ts)

        if policy == POLICY_WALKTHROUGH:
            wt = self._require_certified_walkthrough(
                walkthrough_id, ticket_id)
            method = POLICY_WALKTHROUGH
        elif policy == POLICY_SEGMENTED:
            method = POLICY_SEGMENTED
        else:
            method = "whole"

        act = self._build_activation(
            ticket, doc, cert, route, method=method, actor=actor, ts=ts,
            resources=resources, walkthrough_id=walkthrough_id)
        self._assign(resources, ticket.ticket_id, ts, actor)

        # Fulfil a previously open wait order, if any.
        if ticket.wait is not None and ticket.wait.status != "fulfilled":
            wo = ticket.wait
            wo.status = "fulfilled"
            wo.fulfilled_at = ts
            wo.activation_id = act.activation_id
            wo.wait_minutes = round(
                _minutes_between(wo.opened_at, ts), 1)
            ticket.status = TICKET_ACTIVE
        elif ticket.status == TICKET_WAITING:
            ticket.status = TICKET_ACTIVE
        else:
            ticket.status = TICKET_ACTIVE

        ticket.activation_ids.append(act.activation_id)
        ticket.add_history(ts, actor, "activation_created", {
            "activation_id": act.activation_id, "method": method,
            "basis_id": act.basis_id, "pairs": act.pairs,
            "segments": len(act.segments), "resources": act.resource_ids,
            "walkthrough_id": walkthrough_id})
        self.store.put_ticket(ticket)
        self.store.commit("activation_created", actor, ts, {
            "ticket_id": ticket_id, "activation_id": act.activation_id,
            "method": method, "basis_id": act.basis_id,
            "token": act.token, "segments": len(act.segments),
            "resources": act.resource_ids})
        return act

    def _open_wait(self, ticket: Ticket, *, reason: str,
                   needed_kinds: list[str], actor: str, ts: str) -> WaitOrder:
        if ticket.wait is not None and ticket.wait.status != "fulfilled":
            return ticket.wait
        seq = self.store.state["counters"].get("wait", 0) + 1
        wait_id = self.store.next_id("wait", "W", 3)
        wo = WaitOrder(
            wait_id=wait_id, ticket_id=ticket.ticket_id, opened_at=ts,
            reason=reason, needed_kinds=needed_kinds, queue_seq=seq)
        ticket.wait = wo
        ticket.status = TICKET_WAITING
        ticket.add_history(ts, actor, "wait_ticket_opened",
                           {"wait_id": wait_id, "reason": reason,
                            "needed_kinds": needed_kinds, "queue_seq": seq})
        self.store.put_ticket(ticket)
        self.store.commit("wait_ticket_opened", actor, ts, {
            "ticket_id": ticket.ticket_id, "wait_id": wait_id,
            "reason": reason, "queue_seq": seq})
        return wo

    def _require_certified_walkthrough(self, walkthrough_id: str | None,
                                       ticket_id: str) -> Walkthrough:
        if not walkthrough_id:
            raise ReviewRequiredError(
                "walkthrough 策略需要先由值班长提交现场走查复核单")
        wt = self.store.state["walkthroughs"].get(walkthrough_id)
        if wt is None:
            raise ReviewRequiredError(f"走查单 {walkthrough_id} 不存在")
        wt = Walkthrough.from_dict(wt)
        if wt.conclusion != "certify":
            raise ReviewRequiredError(f"走查单 {walkthrough_id} 结论不是 certify")
        if wt.ticket_id not in (None, ticket_id):
            raise ReviewRequiredError(
                f"走查单 {walkthrough_id} 属于另一张单 {wt.ticket_id}")
        shift = self.store.current_shift()
        if shift is None or not shift.has_permission(wt.reviewer_id, "review"):
            raise AuthorityError("走查复核人当前不在复核权限内")
        return wt

    def _build_activation(self, ticket: Ticket, doc: dict, cert: dict,
                          route, *, method: str, actor: str, ts: str,
                          resources: list[AidResource],
                          walkthrough_id: str | None) -> Activation:
        activation_id = self.store.next_id("activation", "ACT", 4)
        token = self.store.next_id("pass", "PASS", 6)
        route_snapshot = basis_mod._route_snapshot(route)
        act = Activation(
            activation_id=activation_id, ticket_id=ticket.ticket_id,
            basis_id=doc["basis_id"], cert_id=cert["cert_id"], method=method,
            created_at=ts, created_by=actor, route=route_snapshot, token=token,
            resource_ids=[r.resource_id for r in resources],
            walkthrough_id=walkthrough_id)

        if method == POLICY_SEGMENTED:
            specs = segment_specs(route)
            for spec in specs:
                seg_id = f"{activation_id}-S{spec['seq']}"
                seg_token = f"{token}-S{spec['seq']}"
                seg = SegmentActivation(
                    segment_id=seg_id, seq=spec["seq"], label=spec["label"],
                    pair=spec["pair"], edge=spec["edge"], token=seg_token,
                    status=SEG_PENDING)
                act.segments.append(seg)
            # The first confirmed-open segment is enabled immediately.
            if act.segments:
                first = act.segments[0]
                first.status = SEG_ACTIVE
                first.activated_at = ts

        act.pass_text = passes_mod.render_pass_text(
            ticket, act, doc, issued_at=ts)
        act.pass_html = passes_mod.render_pass_html(
            ticket, act, doc, issued_at=ts)
        self.store.put_activation(act)
        self.store.state["passes"][token] = {
            "token": token, "ticket_id": ticket.ticket_id,
            "activation_id": activation_id, "basis_id": doc["basis_id"],
            "issued_at": ts, "has_html": True,
        }
        return act

    # ------------------------------------------------------------------
    # Segment progression (simulated checkpoints at the entrance)
    # ------------------------------------------------------------------
    def activate_next_segment(self, activation_id: str, *, actor: str,
                              at: str | None = None):
        act = self.store.get_activation(activation_id)
        if act.status == ACT_REVOKED:
            raise ConsoleError(f"{activation_id} 已撤销，不能再启用分段")
        nxt = next((s for s in act.segments if s.status == SEG_PENDING), None)
        if nxt is None:
            return None
        nxt.status = SEG_ACTIVE
        nxt.activated_at = self.ts(at)
        self.store.put_activation(act)
        self.store.commit("segment_activated", actor, nxt.activated_at, {
            "activation_id": activation_id, "segment_id": nxt.segment_id,
            "seq": nxt.seq, "pair": nxt.pair, "token": nxt.token})
        return nxt

    def check_in_segment(self, activation_id: str, segment_id: str, *,
                         actor: str, at: str | None = None):
        act = self.store.get_activation(activation_id)
        seg = next((s for s in act.segments if s.segment_id == segment_id), None)
        if seg is None:
            raise ConsoleError(f"分段 {segment_id} 不属于 {activation_id}")
        if seg.status not in (SEG_ACTIVE, SEG_COMPLETED):
            raise ActivationRefused(
                f"分段 {segment_id} 当前状态 {seg.status}，不能签到")
        ts = self.ts(at)
        seg.status = SEG_COMPLETED
        seg.checked_in_at = ts
        ticket = self.store.get_ticket(act.ticket_id)
        ticket.status = TICKET_IN_PROGRESS
        ticket.add_history(ts, actor, "segment_checked_in",
                           {"segment_id": segment_id, "pair": seg.pair})
        all_done = all(s.status == SEG_COMPLETED for s in act.segments)
        if all_done:
            act.status = ACT_COMPLETED
            act.completed_at = ts
            ticket.status = TICKET_COMPLETED
            ticket.add_history(ts, actor, "journey_completed",
                               {"activation_id": activation_id})
            self.release_ticket_resources(ticket.ticket_id, actor=actor, at=ts)
        # Persist the ticket *after* the completion transition (the final
        # segment flips the ticket to completed above).
        self.store.put_ticket(ticket)
        self.store.put_activation(act)
        self.store.commit("segment_checked_in", actor, ts, {
            "activation_id": activation_id, "segment_id": segment_id,
            "all_completed": all_done})
        return seg

    def complete_activation(self, activation_id: str, *, actor: str,
                            at: str | None = None) -> Activation:
        act = self.store.get_activation(activation_id)
        if act.segments:
            for seg in act.segments:
                if seg.status != SEG_COMPLETED:
                    seg.status = SEG_COMPLETED
                    seg.checked_in_at = self.ts(at)
        ts = self.ts(at)
        act.status = ACT_COMPLETED
        act.completed_at = ts
        ticket = self.store.get_ticket(act.ticket_id)
        ticket.status = TICKET_COMPLETED
        ticket.add_history(ts, actor, "journey_completed",
                           {"activation_id": activation_id})
        self.store.put_ticket(ticket)
        self.store.put_activation(act)
        self.release_ticket_resources(ticket.ticket_id, actor=actor, at=ts)
        self.store.commit("activation_completed", actor, ts,
                          {"activation_id": activation_id})
        return act

    # ------------------------------------------------------------------
    # Reassessment after basis / closure changes
    # ------------------------------------------------------------------
    def reconcile_ticket(self, ticket_id: str, *, policy: str = POLICY_WHOLE,
                         actor: str, at: str | None = None,
                         walkthrough_id: str | None = None) -> dict:
        ticket = self.store.get_ticket(ticket_id)
        ts = self.ts(at)
        if ticket.status == TICKET_BLOCKED:
            decision = {"ticket_id": ticket_id, "action": "blocked",
                        "reason": ticket.block_reason}
            self.store.add_decision(decision)
            self.store.save()
            return decision

        doc = self.current_doc()
        cert = cert_for(doc, ticket.letter_id, ticket.event_number, ticket.mode)
        notices = self.store.notices(active_only=True)
        acts_by_id = {a.activation_id: a for a in self.store.activations()}
        current = ticket.current_activation(acts_by_id)

        if current is not None:
            valid, reasons = route_still_activated(
                current.route, doc, cert, notices)
            if valid:
                decision = {
                    "ticket_id": ticket_id, "action": "kept",
                    "activation_id": current.activation_id,
                    "basis_id": current.basis_id,
                    "current_basis_id": doc["basis_id"],
                    "fulfillable_as_committed": True, "reasons": [],
                }
                self.store.add_decision(decision)
                ticket.add_history(ts, actor, "reassessed_kept",
                                   {"activation_id": current.activation_id,
                                    "basis_id": doc["basis_id"]})
                self.store.put_ticket(ticket)
                self.store.commit("ticket_reassessed", actor, ts, decision)
                return decision

            # The committed activation can no longer be honoured as activated:
            # revoke it for real, then repair with a fresh activation/wait.
            current.status = ACT_REVOKED
            current.revoke_reason = "; ".join(reasons)
            current.revoked_at = ts
            self.store.put_activation(current)
            ticket.add_history(ts, actor, "activation_revoked", {
                "activation_id": current.activation_id, "reasons": reasons})
            self.store.put_ticket(ticket)
            self.store.commit("activation_revoked", actor, ts, {
                "ticket_id": ticket_id, "activation_id": current.activation_id,
                "reasons": reasons})

        result = self.serve(ticket_id, policy=policy, actor=actor, at=ts,
                             walkthrough_id=walkthrough_id)
        if isinstance(result, Activation):
            decision = {
                "ticket_id": ticket_id,
                "action": "reactivated" if current is not None else "activated",
                "old_activation_id": current.activation_id if current else None,
                "activation_id": result.activation_id,
                "method": result.method,
                "basis_id": result.basis_id,
                "pairs": result.pairs,
                "fulfillable_as_committed": False if current else True,
                "repair": "new_activation",
            }
        else:
            decision = {
                "ticket_id": ticket_id,
                "action": "wait_opened",
                "wait_id": result.wait_id, "reason": result.reason,
                "fulfillable_as_committed": False,
                "repair": "valid_wait_ticket",
            }
        self.store.add_decision(decision)
        self.store.save()
        return decision

    def reconcile_all(self, *, policy: str = POLICY_WHOLE, actor: str,
                      at: str | None = None) -> list[dict]:
        decisions = []
        for ticket in self.store.tickets():
            if ticket.status == TICKET_COMPLETED:
                continue
            decisions.append(self.reconcile_ticket(
                ticket.ticket_id, policy=policy, actor=actor, at=at))
        return decisions

    def replan_ticket(self, ticket_id: str, *, policy: str = POLICY_WHOLE,
                     actor: str, at: str | None = None) -> Activation | WaitOrder:
        """Desk re-issues guidance from the current basis (e.g. map restored).

        The live activation is revoked and a fresh best route is signed.
        """
        ticket = self.store.get_ticket(ticket_id)
        ts = self.ts(at)
        current = ticket.current_activation(
            {a.activation_id: a for a in self.store.activations()})
        if current is not None:
            current.status = ACT_REVOKED
            current.revoke_reason = "desk_reissue_against_restored_basis"
            current.revoked_at = ts
            self.store.put_activation(current)
            ticket.add_history(ts, actor, "activation_revoked", {
                "activation_id": current.activation_id,
                "reason": current.revoke_reason})
            self.store.put_ticket(ticket)
            self.store.commit("activation_revoked", actor, ts, {
                "ticket_id": ticket_id, "activation_id": current.activation_id,
                "reason": current.revoke_reason})
        return self.serve(ticket_id, policy=policy, actor=actor, at=ts)

    def force_paper_route(self, ticket_id: str, pairs: list[list[str]], *,
                          actor: str, at: str | None = None,
                          paper_label: str = "旧纸指引") -> dict:
        """Guard: try to activate the exact route printed on the old paper.

        This is the safety boundary the task asks for: a paper snapshot is not
        authority.  If any printed pair is absent from the current basis or is
        closed, the attempt is refused and audited -- no activation is made.
        """
        ticket = self.store.get_ticket(ticket_id)
        doc = self.current_doc()
        cert = cert_for(doc, ticket.letter_id, ticket.event_number, ticket.mode)
        notices = self.store.notices(active_only=True)
        legal: set[tuple[str, str]] = set()
        from .policy import _descriptions_for_cert
        for _source, desc in _descriptions_for_cert(doc, cert):
            for e in desc.edges:
                legal.add((e.u, e.v))
                if not e.one_way:
                    legal.add((e.v, e.u))
        reasons = []
        for pair in pairs:
            u, v = pair
            if (u, v) not in legal:
                reasons.append(f"旧纸段 {u}→{v} 在当前依据 {doc['basis_id']} 中无方向支持")
            elif edge_is_blocked(u, v, False, notices):
                reasons.append(f"旧纸段 {u}→{v} 已被值班封闭通知关闭")
        ts = self.ts(at)
        if reasons:
            self.store.commit("paper_activation_denied", actor, ts, {
                "ticket_id": ticket_id, "paper": paper_label,
                "pairs": pairs, "reasons": reasons})
            ticket.add_history(ts, actor, "paper_route_denied",
                               {"paper": paper_label, "reasons": reasons})
            self.store.put_ticket(ticket)
            self.store.save()
            raise ActivationRefused(
                f"拒绝按{paper_label}激活 {ticket_id}：" + "；".join(reasons))
        self.store.commit("paper_route_still_supported", actor, ts, {
            "ticket_id": ticket_id, "pairs": pairs})
        return {"ticket_id": ticket_id, "supported": True, "pairs": pairs}
