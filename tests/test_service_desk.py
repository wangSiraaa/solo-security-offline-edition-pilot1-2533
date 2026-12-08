"""Tests for the verifiable route basis and the on-site service-desk console.

Run with:  python3 -m unittest discover -s tests -v

These cover the new task layer:

* reader-side ``reading_room.basis`` certificates (directions / audience /
  version + checksum verification and tamper detection);
* the ``service_desk`` registry (persistence/reload, live roster);
* the console state machine: real activation vs valid wait ticket, resource
  gating, authority guards for notices / walk-throughs / hand-over, stale-paper
  refusal, map-version reassessment, closure-driven re-activation, segmented
  progression across a shift change, and genuine blocking of ineligible tickets;
* the full ``tools.desk_demo`` replay end-to-end in a temp directory.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from reading_room import basis as basis_mod
from reading_room import routing
from reading_room.edition import load_edition, seal_issue
from reading_room.fixtures import write_fixtures, write_station
from reading_room.supply import SupplyStation
from reading_room.wire import load_mailbox
from service_desk import world
from service_desk.console import (
    ActivationRefused,
    AuthorityError,
    OnSiteConsole,
    ReviewRequiredError,
    ScriptedClock,
)
from service_desk.model import (
    ACT_REVOKED,
    RES_OFF_DUTY,
    Activation,
    TICKET_BLOCKED,
    TICKET_COMPLETED,
    TICKET_WAITING,
    ClosureNotice,
    EdgeRef,
    Visitor,
    WaitOrder,
    Walkthrough,
)
from service_desk.policy import plan_with_closures
from service_desk.store import RegistryStore
from tools.desk_demo import run_demo


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def build_desk_world(tmp: Path):
    """Seal desk base/revised editions with a local station; export bases."""
    root = tmp / "world"
    fx = world.write_desk_fixtures(root / "fixtures")
    station = world.write_desk_station(root / "station")
    bases = {}
    with SupplyStation(station, root / "requests.log") as st:
        for key, fxpath, variant in [
            ("base", fx["issue_desk"], "desk-base"),
            ("rev", fx["issue_desk_revised"], "desk-revised"),
        ]:
            ed = seal_issue(load_mailbox(fxpath), root / f"edition_{key}",
                            base_url=st.base_url)
            doc = basis_mod.build_route_basis(
                ed, map_variant=variant, checkpoints=world.CHECKPOINT_NODES)
            path = basis_mod.write_basis(doc, root / f"basis_{key}.json")
            basis_mod.verify_basis(doc)
            bases[key] = {"doc": doc, "path": path, "edition": ed}
    return root, bases


def open_console(tmp: Path, bases, shift=None, resources=None,
                 clock_ts="2026-12-08T17:00:00"):
    store = RegistryStore(tmp / "state")
    clock = ScriptedClock(clock_ts)
    console = OnSiteConsole(store, now=clock)
    shift = shift or world.shift_day()
    resources = resources if resources is not None else world.resources_day(shift.shift_id)
    console.start_shift(shift, resources, actor="LIN-DA", at=clock_ts)
    console.ingest_basis(bases["base"]["path"], at=clock_ts)
    return store, console, clock, shift


def west_notice(notice_id: str = "CL-T", **kw):
    kw.setdefault("issued_at", "2026-12-08T17:50:00")
    return world.west_half_notice(notice_id=notice_id, **kw)


# ---------------------------------------------------------------------------
# Basis document contract
# ---------------------------------------------------------------------------

class BasisContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sd-basis-"))
        self.root, self.bases = build_desk_world(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_document_records_directions_audience_and_version(self):
        doc = self.bases["base"]["doc"]
        self.assertEqual(doc["format"], basis_mod.BASIS_FORMAT)
        self.assertTrue(doc["basis_id"].startswith("RB-issue1420-desk-desk-base-"))
        self.assertEqual(doc["version"], "issue1420-desk@desk-base")
        self.assertIn("step_free", doc["audiences"])
        certs = {(c["letter_id"], c["event_number"], c["mode"]): c
                 for c in doc["certificates"]}
        sf = certs[("letter_a", "A-101", routing.STEP_FREE)]
        self.assertEqual(sf["audience"], "step_free")
        self.assertIn("行动不便", sf["audience_label"])
        self.assertEqual(sf["route"]["pairs"], world.WEST_PAPER_PAIRS)
        self.assertFalse(sf["route"]["has_stairs"])
        std = certs[("letter_a", "A-101", routing.STANDARD)]
        self.assertTrue(std["route"]["has_stairs"])
        self.assertEqual(std["audience"], "general")
        # The actual map asset identity is pinned with a sha256.
        ref = doc["map_identity"]["letter_map_ref"]
        self.assertEqual(ref["asset_id"], "map_desk_a")
        self.assertEqual(len(ref["sha256"]), 64)
        self.assertTrue(doc["checksum"].startswith("sha256:"))

    def test_revised_map_changes_basis_content_and_route(self):
        base = self.bases["base"]["doc"]
        rev = self.bases["rev"]["doc"]
        self.assertNotEqual(base["basis_id"], rev["basis_id"])
        rev_sf = next(c for c in rev["certificates"]
                      if c["letter_id"] == "letter_a" and c["event_number"] == "A-101"
                      and c["mode"] == routing.STEP_FREE)
        self.assertEqual(rev_sf["route"]["pairs"], world.EAST_ROUTE_PAIRS)
        # Letter B (text only) is identical in both variants.
        b_base = next(c for c in base["certificates"] if c["letter_id"] == "letter_b"
                      and c["mode"] == routing.STEP_FREE)
        b_rev = next(c for c in rev["certificates"] if c["letter_id"] == "letter_b"
                     and c["mode"] == routing.STEP_FREE)
        self.assertEqual(b_base["route"]["pairs"], b_rev["route"]["pairs"])

    def test_checksum_tamper_is_detected(self):
        path = self.bases["base"]["path"]
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["certificates"][0]["route"]["pairs"][0][0] = "gate" and "hacked"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(basis_mod.BasisError):
            basis_mod.load_basis(path)

    def test_verify_replans_every_certificate(self):
        report = basis_mod.verify_basis(self.bases["rev"]["doc"])
        self.assertTrue(report["ok"])
        self.assertEqual(report["certificates"], 4)

    def test_original_issue1420_example_through_basis(self):
        """The attached one-way example material also exports correctly."""
        fx = self.tmp / "orig_fx"
        st = self.tmp / "orig_station"
        write_fixtures(fx)
        write_station(st)
        with SupplyStation(st, self.tmp / "orig.log") as srv:
            rev_ed = seal_issue(load_mailbox(fx / "issue_revised_map.json"),
                                self.tmp / "orig_rev_ed", base_url=srv.base_url)
        doc = basis_mod.build_route_basis(rev_ed, map_variant="map_a-revised")
        cert = basis_mod.cert_for(doc, "letter_a", "A-101", routing.STEP_FREE)
        pairs = cert["route"]["pairs"]
        self.assertNotIn(["lobby", "west_corridor"], pairs)
        self.assertIn(["east_corridor", "venue"], pairs)


# ---------------------------------------------------------------------------
# Registry persistence / live roster
# ---------------------------------------------------------------------------

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sd-store-"))
        _, self.bases = build_desk_world(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_registry_survives_reload_and_records_events(self):
        store, console, clock, _ = open_console(self.tmp / "run", self.bases)
        t = console.intake(Visitor("V1", "甲", "wheelchair"), "letter_a", "A-101",
                          actor="CHEN-XIAO", at="2026-12-08T17:32:00")
        act = console.serve(t.ticket_id, actor="CHEN-XIAO",
                           at="2026-12-08T17:33:00")
        # Reload in a brand-new store/console over the same directory.
        store2 = RegistryStore(store.dir)
        self.assertEqual(store2.get_ticket(t.ticket_id).status, "active")
        self.assertEqual(store2.get_activation(act.activation_id).pairs,
                         world.WEST_PAPER_PAIRS)
        kinds = [e["kind"] for e in store2.read_events()]
        self.assertIn("ticket_intake", kinds)
        self.assertIn("activation_created", kinds)
        rows = store2.roster_rows()
        self.assertEqual(len(rows), 1)
        md = store2.roster_markdown()
        self.assertIn(t.ticket_id, md)
        self.assertIn("甲", md)


# ---------------------------------------------------------------------------
# Console: activation, resources, map/closure reassessment
# ---------------------------------------------------------------------------

class FidelityConsoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sd-fid-"))
        _, self.bases = build_desk_world(self.tmp)
        self.store, self.desk, self.clock, self.shift = open_console(
            self.tmp / "desk", self.bases)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_open_wheelchair_ticket_activates_west_and_assigns_aid(self):
        t = self.desk.intake(Visitor("V101", "林岚", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO",
                             at="2026-12-08T16:35:00")
        act = self.desk.serve(t.ticket_id, policy="whole", actor="CHEN-XIAO",
                              at="2026-12-08T16:36:00")
        self.assertIsInstance(act, Activation)
        self.assertEqual(act.pairs, world.WEST_PAPER_PAIRS)
        self.assertEqual(act.method, "whole")
        self.assertIn(self.bases["base"]["doc"]["basis_id"], act.basis_id)
        self.assertIn("通行令牌", act.pass_text)
        self.assertTrue(act.pass_html.startswith("<!doctype html>"))
        self.assertEqual(self.store.get_resource("WC-01").assigned_ticket,
                         t.ticket_id)
        self.assertEqual(self.store.get_ticket(t.ticket_id).status, "active")

    def test_standard_ticket_may_use_stairs(self):
        t = self.desk.intake(Visitor("V102", "赵磊", "ambulatory"),
                             "letter_b", "B-202", actor="CHEN-XIAO")
        act = self.desk.serve(t.ticket_id, actor="CHEN-XIAO")
        self.assertTrue(act.route["has_stairs"])
        self.assertIn(["lobby", "venue"], act.pairs)
        self.assertEqual(act.resource_ids, [])

    def test_map_only_change_revokes_and_reactivates(self):
        t = self.desk.intake(Visitor("V101", "林岚", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO")
        old = self.desk.serve(t.ticket_id, actor="CHEN-XIAO")
        self.desk.ingest_basis(self.bases["rev"]["path"], at="2026-12-08T16:50:00")
        dec = self.desk.reconcile_ticket(t.ticket_id, policy="whole",
                                         actor="CHEN-XIAO",
                                         at="2026-12-08T16:51:00")
        self.assertEqual(dec["action"], "reactivated")
        self.assertEqual(dec["pairs"], world.EAST_ROUTE_PAIRS)
        old_rec = self.store.get_activation(old.activation_id)
        self.assertEqual(old_rec.status, ACT_REVOKED)
        self.assertIn("not supported by the current basis", old_rec.revoke_reason)
        new_rec = self.store.get_activation(dec["activation_id"])
        self.assertEqual(new_rec.basis_id, self.bases["rev"]["doc"]["basis_id"])
        # The wheelchair stays assigned to the same ticket across re-activation.
        self.assertEqual(self.store.get_resource("WC-01").assigned_ticket,
                         t.ticket_id)

    def test_restore_then_closure_forces_east_with_real_revocation(self):
        t = self.desk.intake(Visitor("V101", "林岚", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO")
        self.desk.serve(t.ticket_id, actor="CHEN-XIAO")
        # Map revision then restore (same content id).
        self.desk.ingest_basis(self.bases["rev"]["path"], at="16:50")
        self.desk.reconcile_ticket(t.ticket_id, actor="CHEN-XIAO", at="16:51")
        restore = self.tmp / "restore.json"
        basis_mod.write_basis(self.bases["base"]["doc"], restore)
        self.desk.ingest_basis(restore, at="17:00")
        restored = self.desk.replan_ticket(t.ticket_id, actor="CHEN-XIAO",
                                           at="17:02")
        self.assertEqual(restored.pairs, world.WEST_PAPER_PAIRS)
        # Only the live closure changes now.
        self.desk.ingest_notice(west_notice(notice_id="CL-FID-1",
                                            issued_at="2026-12-08T17:05:00",
                                            issuer_id="LIN-DA"),
                                actor="LIN-DA", at="17:05")
        dec = self.desk.reconcile_ticket(t.ticket_id, policy="whole",
                                          actor="CHEN-XIAO", at="17:06")
        self.assertEqual(dec["pairs"], world.EAST_ROUTE_PAIRS)
        revoked = self.store.get_activation(restored.activation_id)
        self.assertEqual(revoked.status, ACT_REVOKED)
        self.assertIn("closed by a duty notice", revoked.revoke_reason)

    def test_unauthorized_notice_is_rejected_and_audited(self):
        fake = ClosureNotice("CL-FAKE", "STRANGER", "外人",
                              "2026-12-08T17:51:00", self.shift.shift_id,
                              "伪造", [])
        with self.assertRaises(AuthorityError):
            self.desk.ingest_notice(fake, actor="STRANGER", at="17:51")
        self.assertIsNone(self.store.state["notices"].get("CL-FAKE"))
        kinds = [e["kind"] for e in self.store.read_events()]
        self.assertIn("notice_rejected", kinds)

    def test_tampered_basis_is_refused_by_console(self):
        bad = self.tmp / "bad.json"
        raw = json.loads(self.bases["base"]["path"].read_text(encoding="utf-8"))
        raw["basis_id"] = "RB-FORGED"
        bad.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(basis_mod.BasisError):
            self.desk.ingest_basis(bad)

    def test_stale_paper_route_is_refused_after_closure(self):
        t = self.desk.intake(Visitor("V101", "林岚", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO")
        self.desk.serve(t.ticket_id, actor="CHEN-XIAO")
        self.desk.ingest_notice(west_notice(), actor="GUO-AN", at="17:50")
        with self.assertRaises(ActivationRefused) as ctx:
            self.desk.force_paper_route(t.ticket_id, world.WEST_PAPER_PAIRS,
                                       actor="CHEN-XIAO", at="17:52")
        self.assertIn("封闭", str(ctx.exception))
        kinds = [e["kind"] for e in self.store.read_events()]
        self.assertIn("paper_activation_denied", kinds)


# ---------------------------------------------------------------------------
# Late closure + segmented method + shift change + waits + blocks
# ---------------------------------------------------------------------------

class LateShiftScenarioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sd-late-"))
        _, self.bases = build_desk_world(self.tmp)
        self.store, self.desk, self.clock, self.s1 = open_console(
            self.tmp / "late", self.bases, clock_ts="2026-12-08T17:00:00")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _segmented_late_visitor(self):
        t = self.desk.intake(Visitor("V301", "何静", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO",
                             at="2026-12-08T17:32:00")
        first = self.desk.serve(t.ticket_id, policy="whole", actor="CHEN-XIAO",
                                at="2026-12-08T17:33:00")
        self.desk.visitor_event(t.ticket_id, "visitor_departed",
                                actor="SIM", at="2026-12-08T17:40:00")
        self.desk.ingest_notice(west_notice("CL-3001"), actor="GUO-AN",
                                at="2026-12-08T17:50:00")
        dec = self.desk.reconcile_ticket(t.ticket_id, policy="segmented",
                                         actor="CHEN-XIAO",
                                         at="2026-12-08T17:53:00")
        act = self.store.get_activation(dec["activation_id"])
        return t, first, act

    def test_segmented_activation_progresses_across_shift_reload(self):
        t, first, act = self._segmented_late_visitor()
        self.assertEqual(act.method, "segmented")
        self.assertEqual(len(act.segments), 4)
        self.assertEqual(act.pairs, world.EAST_ROUTE_PAIRS)
        self.assertEqual(act.segments[0].status, "active")  # auto-enabled
        # First checkpoint before hand-over.
        self.desk.check_in_segment(act.activation_id, act.segments[0].segment_id,
                                   actor="CHEN-XIAO", at="2026-12-08T17:58:00")
        # Hand-over.
        self.desk.update_resource("ESC-01", status=RES_OFF_DUTY, actor="LIN-DA",
                                  at="2026-12-08T18:00:00")
        s2 = world.shift_evening()
        snap = self.desk.handover(s2, world.resources_evening_additions(s2.shift_id),
                                  actor="LIN-DA", at="2026-12-08T18:00:00")
        self.assertIn(t.ticket_id, snap["tickets_carried"])
        self.assertIn(act.activation_id, snap["activations_carried"])
        self.assertIn("CL-3001", snap["notices_carried"])
        # Reload in a fresh console, continue as the new-shift clerk.
        store2 = RegistryStore(self.store.dir)
        desk2 = OnSiteConsole(store2, now=ScriptedClock("2026-12-08T18:01:00"))
        self.assertEqual(store2.current_shift().officer_id, "WANG-AN")
        self.assertEqual(desk2.current_doc()["basis_id"],
                         self.bases["base"]["doc"]["basis_id"])
        seg2 = desk2.activate_next_segment(act.activation_id, actor="SUN-YUE",
                                           at="2026-12-08T18:02:00")
        desk2.check_in_segment(act.activation_id, seg2.segment_id,
                               actor="SUN-YUE", at="2026-12-08T18:08:00")
        seg3 = desk2.activate_next_segment(act.activation_id, actor="SUN-YUE",
                                           at="2026-12-08T18:10:00")
        desk2.check_in_segment(act.activation_id, seg3.segment_id,
                               actor="SUN-YUE", at="2026-12-08T18:16:00")
        seg4 = desk2.activate_next_segment(act.activation_id, actor="SUN-YUE",
                                           at="2026-12-08T18:18:00")
        desk2.check_in_segment(act.activation_id, seg4.segment_id,
                               actor="SUN-YUE", at="2026-12-08T18:25:00")
        done = store2.get_activation(act.activation_id)
        self.assertEqual(done.status, "completed")
        self.assertTrue(all(s.status == "completed" for s in done.segments))
        self.assertEqual(store2.get_ticket(t.ticket_id).status, TICKET_COMPLETED)
        self.assertEqual(store2.get_resource("WC-01").status, "available")
        # The old whole west activation stays revoked.
        self.assertEqual(store2.get_activation(first.activation_id).status,
                         ACT_REVOKED)

    def test_clerk_cannot_hand_over_shift(self):
        s2 = world.shift_evening()
        with self.assertRaises(AuthorityError):
            self.desk.handover(s2, [], actor="CHEN-XIAO",
                               at="2026-12-08T18:00:00")

    def test_resource_shortage_opens_valid_wait_ticket_then_fulfils(self):
        # Two wheelchair visitors occupy WC-01 and WC-02.
        t_a = self.desk.intake(Visitor("VA", "甲", "wheelchair"),
                               "letter_a", "A-101", actor="CHEN-XIAO",
                               at="2026-12-08T17:30:00")
        a_a = self.desk.serve(t_a.ticket_id, actor="CHEN-XIAO",
                              at="2026-12-08T17:31:00")
        t_b = self.desk.intake(Visitor("VB", "乙", "wheelchair"),
                               "letter_a", "A-101", actor="CHEN-XIAO",
                               at="2026-12-08T17:32:00")
        a_b = self.desk.serve(t_b.ticket_id, actor="CHEN-XIAO",
                              at="2026-12-08T17:33:00")
        # Assisted visitor needs a wheelchair + escort; no chair free.
        t_c = self.desk.intake(Visitor("VC", "丙", "assisted"),
                                "letter_a", "A-101", actor="CHEN-XIAO",
                                at="2026-12-08T17:40:00")
        result = self.desk.serve(t_c.ticket_id, actor="CHEN-XIAO",
                                 at="2026-12-08T17:40:00")
        self.assertIsInstance(result, WaitOrder)
        self.assertEqual(result.status, "waiting")
        self.assertIn("wheelchair", result.reason)
        self.assertEqual(self.store.get_ticket(t_c.ticket_id).status, TICKET_WAITING)
        # The wait ticket is in the persisted roster.
        row = next(r for r in self.store.roster_rows() if r["ticket_id"] == t_c.ticket_id)
        self.assertIn("W-001", row["wait"])
        # Devices return as earlier visitors finish.
        self.desk.complete_activation(a_a.activation_id, actor="CHEN-XIAO",
                                      at="2026-12-08T18:20:00")
        self.desk.complete_activation(a_b.activation_id, actor="CHEN-XIAO",
                                      at="2026-12-08T18:25:00")
        fulfilled = self.desk.serve(t_c.ticket_id, actor="CHEN-XIAO",
                                    at="2026-12-08T18:26:00")
        self.assertNotIsInstance(fulfilled, WaitOrder)
        # This resource-only scenario has no closure notice, so the planner
        # signs the cheapest evidenced route: the base-map west detour.
        self.assertEqual(fulfilled.pairs, world.WEST_PAPER_PAIRS)
        self.assertEqual(set(fulfilled.resource_ids), {"WC-01", "ESC-01"})
        fresh = self.store.get_ticket(t_c.ticket_id)
        self.assertEqual(fresh.wait.status, "fulfilled")
        self.assertEqual(fresh.wait.wait_minutes, 46.0)

    def test_ineligible_ticket_is_blocked_and_cannot_serve(self):
        t = self.desk.intake(Visitor("VD", "丁", "ambulatory"),
                             "letter_a", "A-999", actor="CHEN-XIAO",
                             at="2026-12-08T18:12:00")
        self.assertEqual(t.status, TICKET_BLOCKED)
        self.assertTrue(t.block_reason)
        with self.assertRaises(Exception):
            self.desk.serve(t.ticket_id, actor="SUN-YUE")
        rows = {r["ticket_id"]: r for r in self.store.roster_rows()}
        self.assertEqual(rows[t.ticket_id]["status"], "blocked")
        # No activation or pass exists for it.
        self.assertEqual(t.activation_ids, [])

    def test_walkthrough_policy_requires_review_authority(self):
        t = self.desk.intake(Visitor("VW", "戊", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO",
                             at="2026-12-08T17:20:00")
        self.desk.ingest_notice(west_notice("CL-W1",
                                            issued_at="2026-12-08T17:40:00"),
                                actor="GUO-AN", at="17:40")
        with self.assertRaises(ReviewRequiredError):
            self.desk.serve(t.ticket_id, policy="walkthrough",
                            actor="CHEN-XIAO", at="17:41")
        bad = Walkthrough("WT-BAD", t.ticket_id, self.s1.shift_id, "CHEN-XIAO",
                          "陈晓", "2026-12-08T17:42:00", ["CHEN-XIAO"],
                          world.WEST_PAPER_PAIRS, "certify")
        with self.assertRaises(AuthorityError):
            self.desk.submit_walkthrough(bad, actor="CHEN-XIAO", at="17:42")
        wt = Walkthrough("WT-001", t.ticket_id, self.s1.shift_id, "LIN-DA",
                         "林达", "2026-12-08T17:45:00",
                         ["LIN-DA", "CHEN-XIAO"],
                         world.WEST_PAPER_PAIRS + world.EAST_ROUTE_PAIRS,
                         "certify")
        self.desk.submit_walkthrough(wt, actor="LIN-DA", at="17:45")
        act = self.desk.serve(t.ticket_id, policy="walkthrough",
                              walkthrough_id="WT-001", actor="LIN-DA",
                              at="17:46")
        self.assertEqual(act.method, "walkthrough")
        self.assertEqual(act.walkthrough_id, "WT-001")
        self.assertEqual(act.pairs, world.EAST_ROUTE_PAIRS)

    def test_no_stepfree_route_without_escort_opens_route_wait(self):
        """If every step-free passage is closed, no activation is invented."""
        doc = self.bases["base"]["doc"]
        cert = basis_mod.cert_for(doc, "letter_a", "A-101", routing.STEP_FREE)
        # Close every edge of both step-free corridors (west chain + east chain).
        notices = [ClosureNotice(
            "CL-ALL", "LIN-DA", "值班长", "2026-12-08T17:50:00",
            self.s1.shift_id, "全通道封闭",
            blocks=[
                EdgeRef("gate", "lobby", "both"),
                EdgeRef("lobby", "west_a", "both"),
                EdgeRef("west_a", "west_b", "both"),
                EdgeRef("west_b", "venue", "both"),
                EdgeRef("lobby", "east_a", "both"),
                EdgeRef("east_a", "east_b", "both"),
                EdgeRef("east_b", "venue", "both"),
            ])]
        self.assertIsNone(plan_with_closures(doc, cert, notices))
        t = self.desk.intake(Visitor("VE", "己", "wheelchair"),
                             "letter_a", "A-101", actor="CHEN-XIAO")
        self.desk.ingest_notice(notices[0], actor="LIN-DA", at="17:50")
        result = self.desk.serve(t.ticket_id, actor="CHEN-XIAO", at="17:51")
        self.assertIsInstance(result, WaitOrder)
        self.assertIn("no_step_free_route", result.reason)


# ---------------------------------------------------------------------------
# The committed demo script itself must pass end-to-end
# ---------------------------------------------------------------------------

class DemoReplayTests(unittest.TestCase):
    def test_desk_demo_run_is_green_and_writes_artifacts(self):
        tmp = Path(tempfile.mkdtemp(prefix="sd-demo-"))
        try:
            summary = run_demo(tmp / "desk_demo")
            self.assertEqual(summary["failures"], [])
            self.assertEqual(summary["passed"], summary["checks"])
            self.assertGreaterEqual(summary["checks"], 39)
            self.assertEqual(summary["late"]["wait_minutes"], 18.0)
            out = Path(summary["output_dir"])
            for rel in ("TRANSCRIPT.txt", "summary.json",
                        "fidelity/roster.md", "late/roster.md",
                        "fidelity/state/state.json",
                        "late/state/events.jsonl",
                        "old_paper/guide_A101_stepfree_base.txt"):
                self.assertTrue((out / rel).exists(), rel)
            # The headline answer is present in the transcript.
            transcript = (out / "TRANSCRIPT.txt").read_text(encoding="utf-8")
            self.assertIn("east_b → venue", transcript)
            self.assertIn("分段启用", transcript)
            self.assertIn("换班", transcript)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
