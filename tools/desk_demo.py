#!/usr/bin/env python3
"""End-to-end replay of the service-desk / arrival-console task story.

One deterministic script, one registry per scenario, exercising:

  A. the reader side exports versioned, checksummed route bases from the
     simulated venue map (base west detour vs revised one-way east detour);
  B. **fidelity run** -- the SAME service desk runs the open normal ticket,
     then the entrance map is changed only, then the map is restored and only
     the on-site half-corridor closure changes; the originally committed ticket
     shows fulfillability and every real activation/revocation action;
  C. **late-closure / shift-change run** -- the closure arrives after the
     wheelchair visitor departed; the chosen method is *segmented activation*
     around confirmed-open segments; the same notice is processed for a normal
     ticket; a shift hand-over reloads the registry in a fresh console; a
     qualified visitor waits (device/escort queue) and is later really served;
     an ineligible ticket is genuinely blocked and a stale-paper route is
     refused by the guard;
  D. the alternative *walk-through whole-segment* method is demonstrated too;
  E. the console policy is bridged to the attached ``issue1420`` one-way
     example (the same material checked in the pristine git worktree).

Usage:  python3 tools/desk_demo.py [output-dir]
Exit code 0 only if every internal assertion holds.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from reading_room import basis as basis_mod
from reading_room import reader, routing
from reading_room.edition import seal_issue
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
    RES_OFF_DUTY,
    ClosureNotice,
    EdgeRef,
    Visitor,
    WaitOrder,
    Walkthrough,
)
from service_desk.policy import plan_with_closures, route_still_activated
from service_desk.store import RegistryStore

DEFAULT_OUT = ROOT / "work" / "desk_demo"


class Reporter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failures: list[str] = []
        self.checks = 0

    def add(self, text: str = "") -> None:
        self.lines.append(text)
        print(text)

    def section(self, title: str) -> None:
        bar = "=" * 78
        self.add("")
        self.add(bar)
        self.add(title)
        self.add(bar)

    def check(self, cond: bool, ok: str, fail: str | None = None) -> None:
        self.checks += 1
        if cond:
            self.add(f"  [PASS] {ok}")
        else:
            msg = fail or ok
            self.failures.append(msg)
            self.add(f"  [FAIL] {msg}")

    def kv(self, obj) -> str:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


# ---------------------------------------------------------------------------
# World preparation: seal desk maps + export bases
# ---------------------------------------------------------------------------

def prepare_world(out: Path, rep: Reporter) -> dict:
    root = out / "world"
    fx = world.write_desk_fixtures(root / "fixtures")
    station = world.write_desk_station(root / "station")
    env = {"root": root, "bases": {}}
    with SupplyStation(station, root / "requests.log") as st:
        for key, fxpath, variant in [
            ("base", fx["issue_desk"], "desk-base"),
            ("rev", fx["issue_desk_revised"], "desk-revised"),
        ]:
            ed = seal_issue(
                load_mailbox(fxpath), root / f"edition_{key}",
                base_url=st.base_url)
            doc = basis_mod.build_route_basis(
                ed, map_variant=variant, checkpoints=world.CHECKPOINT_NODES)
            path = basis_mod.write_basis(doc, root / f"basis_{key}.json")
            basis_mod.verify_basis(doc)
            env["bases"][key] = {"doc": doc, "path": path, "edition": ed}
            rep.add(f"  依据已导出并自校验：{doc['basis_id']} "
                    f"({doc['version']}, {len(doc['certificates'])} 证书)")
    # The printed old paper: reader-side offline guidance for letter A / A-101
    # / step_free from the BASE map edition -- the paper that is already out.
    paper_dir = out / "old_paper"
    paper_dir.mkdir(parents=True, exist_ok=True)
    base_ed = env["bases"]["base"]["edition"]
    a = base_ed.letter("letter_a")
    txt = reader.render_guidance_text(
        base_ed, a, "A-101", mode=routing.STEP_FREE)
    html = reader.render_guidance_html(
        base_ed, a, "A-101", mode=routing.STEP_FREE)
    (paper_dir / "guide_A101_stepfree_base.txt").write_text(txt, encoding="utf-8")
    (paper_dir / "guide_A101_stepfree_base.html").write_text(html, encoding="utf-8")
    env["old_paper_txt"] = paper_dir / "guide_A101_stepfree_base.txt"
    rep.add(f"  旧纸已出纸留存：{env['old_paper_txt'].relative_to(out)}"
            f"（内容为 base 地图西廊路线快照）")
    return env


def write_pass_file(directory: Path, name: str, act) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / f"{name}.txt"
    p.write_text(act.pass_text, encoding="utf-8")
    (directory / f"{name}.html").write_text(act.pass_html, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# Scenario A: same desk -- open normal ticket -> map only -> restore -> closure
# ---------------------------------------------------------------------------

def run_fidelity(out: Path, env: dict, rep: Reporter) -> dict:
    rep.section("场景一 · 同一服务台：开放正常单 → 只改进场地图 → 恢复地图 → 只改现场封锁")
    d = out / "fidelity"
    store = RegistryStore(d / "state")
    clock = ScriptedClock("2026-12-08T16:30:00")
    desk = OnSiteConsole(store, now=clock)

    shift = world.shift_day()
    shift.shift_id = "S-FID-20261208"
    shift.label = "服务台回放班 16:30–17:10"
    resources = world.resources_day(shift.shift_id)
    desk.start_shift(shift, resources, actor="LIN-DA", at="2026-12-08T16:30:00")
    desk.ingest_basis(env["bases"]["base"]["path"], at="2026-12-08T16:31:00")
    base_id = env["bases"]["base"]["doc"]["basis_id"]
    rev_id = env["bases"]["rev"]["doc"]["basis_id"]
    rep.add(f"  当前依据版本：{base_id}（base 西廊绕行）")

    # ---- open: mobility visitor + normal ticket -------------------------
    clock.set("2026-12-08T16:35:00")
    v101 = Visitor("V101", "林岚", "wheelchair")
    t1 = desk.intake(
        v101, "letter_a", "A-101", actor="CHEN-XIAO",
        paper_ref={"artifact": str(env["old_paper_txt"]),
                   "printed_at": "2026-12-08T16:20:00", "basis_id": base_id},
        at="2026-12-08T16:35:00")
    act1 = desk.serve(t1.ticket_id, policy="whole", actor="CHEN-XIAO",
                       at="2026-12-08T16:36:00")
    write_pass_file(d / "passes", f"{t1.ticket_id}_1_west_open", act1)
    desk.visitor_event(t1.ticket_id, "pass_handed_at_entrance",
                       actor="CHEN-XIAO", detail={"token": act1.token},
                       at="2026-12-08T16:40:00")
    wc01 = store.get_resource("WC-01")
    rep.add(f"  开放正常单 {t1.ticket_id}（{v101.name}·轮椅）：激活 {act1.activation_id}"
            f" 路线 {act1.pairs} 令牌 {act1.token}；WC-01 分配给 {wc01.assigned_ticket}")
    rep.check(act1.pairs == world.WEST_PAPER_PAIRS,
               "开放时轮椅单按 base 地图真实激活西廊全程无阶路线")
    rep.check(wc01.assigned_ticket == t1.ticket_id, "当班轮椅 WC-01 真实占用到该单")

    clock.set("2026-12-08T16:45:00")
    v102 = Visitor("V102", "赵磊", "ambulatory")
    t2 = desk.intake(v102, "letter_b", "B-202", actor="CHEN-XIAO",
                     at="2026-12-08T16:45:00")
    act2 = desk.serve(t2.ticket_id, policy="whole", actor="CHEN-XIAO",
                      at="2026-12-08T16:46:00")
    write_pass_file(d / "passes", f"{t2.ticket_id}_stairs_normal", act2)
    rep.add(f"  普通单 {t2.ticket_id}（{v102.name}·通用）：激活 {act2.activation_id}"
            f" 路线 {act2.pairs}（含楼梯={act2.route['has_stairs']}，通用人群允许）")
    rep.check(act2.route["has_stairs"] is True and ["lobby", "venue"] in act2.pairs,
              "普通单在开放时选到公共图楼梯近路并真实激活")

    # ---- only the entrance map changes ----------------------------------
    clock.set("2026-12-08T16:50:00")
    desk.ingest_basis(env["bases"]["rev"]["path"], at="2026-12-08T16:50:00")
    rep.add(f"\n  【只修改进场地图】读者端发布修订依据 {rev_id}（西廊入口边改单向）")
    decisions_map = desk.reconcile_all(policy="whole", actor="CHEN-XIAO",
                                       at="2026-12-08T16:51:00")
    dm1 = next(x for x in decisions_map if x["ticket_id"] == t1.ticket_id)
    dm2 = next(x for x in decisions_map if x["ticket_id"] == t2.ticket_id)
    rep.add("  换图后逐单复核决定：")
    for x in decisions_map:
        rep.add("    " + rep.kv(x).replace("\n", "\n    "))

    old_act1 = store.get_activation(act1.activation_id)
    new_act1 = store.get_activation(dm1["activation_id"])
    write_pass_file(d / "passes", f"{t1.ticket_id}_2_east_maprev", new_act1)
    rep.check(dm1["action"] == "reactivated" and dm1["pairs"] == world.EAST_ROUTE_PAIRS,
              "原已承诺的轮椅单在换图后判定原西廊激活不能兑现，真实改激活东廊",
              f"got {dm1.get('action')} {dm1.get('pairs')}")
    rep.check(old_act1.status == "revoked" and old_act1.revoke_reason,
              f"旧激活 {act1.activation_id} 被真实撤销（原因：{old_act1.revoke_reason}）")
    rep.check(new_act1.basis_id == rev_id, "新激活绑定修订版依据版本")
    rep.check(store.get_resource("WC-01").assigned_ticket == t1.ticket_id,
              "换图不夺回来客正在使用的轮椅（设备分配随单延续）")
    rep.check(dm2["action"] == "kept" and dm2["activation_id"] == act2.activation_id,
              "普通单依据公共图/乙信文字，甲信地图修订不影响其楼梯激活，保持有效")

    # The old paper route is now unsupported even before any closure.
    clock.set("2026-12-08T16:52:00")
    paper_denied_map = False
    try:
        desk.force_paper_route(t1.ticket_id, world.WEST_PAPER_PAIRS,
                               actor="CHEN-XIAO", at="2026-12-08T16:52:00",
                               paper_label="16:20 旧纸西廊指引")
    except ActivationRefused as exc:
        paper_denied_map = True
        rep.add(f"  旧纸强激被控制台拦下：{exc}")
    rep.check(paper_denied_map, "按旧纸西廊段强行激活被安全守卫真实拒绝（地图版本已变）")

    # ---- restore the map (same content id) ------------------------------
    clock.set("2026-12-08T17:00:00")
    restore_path = d / "basis_base_restore.json"
    basis_mod.write_basis(env["bases"]["base"]["doc"], restore_path)
    desk.ingest_basis(restore_path, at="2026-12-08T17:00:00")
    rep.add(f"\n  【恢复地图】重新切回 {base_id}（内容哈希相同，basis_id 不变）")
    restored = desk.replan_ticket(t1.ticket_id, policy="whole", actor="CHEN-XIAO",
                                  at="2026-12-08T17:02:00")
    write_pass_file(d / "passes", f"{t1.ticket_id}_3_west_maprestored", restored)
    rep.add(f"  服务台按恢复后的依据重新签出：{restored.activation_id} {restored.pairs}")
    rep.check(restored.pairs == world.WEST_PAPER_PAIRS and restored.basis_id == base_id,
              "地图恢复后服务台按原地图西廊路线重新激活（真实新激活，非纸面声明）")

    # ---- only the on-site temporary closure changes ---------------------
    clock.set("2026-12-08T17:05:00")
    notice = world.west_half_notice(
        "CL-FID-1", issued_at="2026-12-08T17:05:00",
        shift_id=shift.shift_id, issuer_id="LIN-DA")
    desk.ingest_notice(notice, actor="LIN-DA", at="2026-12-08T17:05:00")
    rep.add(f"\n  【只改现场临时封锁】{notice.notice_id}：{notice.reason}")
    decisions_cl = desk.reconcile_all(policy="whole", actor="CHEN-XIAO",
                                       at="2026-12-08T17:06:00")
    dc1 = next(x for x in decisions_cl if x["ticket_id"] == t1.ticket_id)
    dc2 = next(x for x in decisions_cl if x["ticket_id"] == t2.ticket_id)
    for x in decisions_cl:
        rep.add("    " + rep.kv(x).replace("\n", "\n    "))
    final_act1 = store.get_activation(dc1["activation_id"])
    write_pass_file(d / "passes", f"{t1.ticket_id}_4_FINAL_east_after_closure",
                     final_act1)
    rep.add("")
    rep.add(f"  ★ 题眼回答：旧纸西廊指引 + 西廊南半段封闭后，服务台仍能为"
            f"行动不便来客激活的路线是——东廊两段平层（随信文字方向）："
            f"{' → '.join(final_act1.route['nodes'])}")
    rep.check(dc1["action"] == "reactivated" and dc1["pairs"] == world.EAST_ROUTE_PAIRS,
              "半条西廊封闭后，原承诺单显示西廊不能兑现并真实改激活东廊")
    restored_act = store.get_activation(restored.activation_id)
    rep.check("closed by a duty notice" in (restored_act.revoke_reason or ""),
              f"恢复后那一段西廊激活因封闭通知被撤销（原因：{restored_act.revoke_reason}）")
    rep.check(dc2["action"] == "kept",
              "同一封闭消息不影响普通单的楼梯近路（封闭范围仅西廊半段）")

    # ---- reload the registry in a fresh console (roster is live) --------
    store2 = RegistryStore(d / "state")
    desk2 = OnSiteConsole(store2, now=ScriptedClock("2026-12-08T17:10:00"))
    rows = store2.roster_rows()
    (d / "roster.md").write_text(store2.roster_markdown(), encoding="utf-8")
    (d / "roster.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    reloaded_t1 = store2.get_ticket(t1.ticket_id)
    reloaded_cur = reloaded_t1.current_activation(
        {a.activation_id: a for a in store2.activations()})
    rep.check(reloaded_cur.activation_id == dc1["activation_id"]
              and reloaded_cur.pairs == world.EAST_ROUTE_PAIRS,
              "新进程重载注册表后，最终东廊激活与单据状态完整保留（名单不是打印件）")
    # The reloaded console can still perform a real transition.
    desk2.complete_activation(act2.activation_id, actor="CHEN-XIAO",
                              at="2026-12-08T17:12:00")
    rep.check(store2.get_ticket(t2.ticket_id).status == "completed",
              "重载后的控制台仍可对普通单执行真实完结动作")
    rep.add(f"  实时名单已写出：{d/'roster.md'}（{len(rows)} 行，由注册表状态生成）")

    return {
        "dir": str(d),
        "ticket_wheelchair": t1.ticket_id,
        "ticket_normal": t2.ticket_id,
        "basis_base": base_id, "basis_revised": rev_id,
        "final_activation": dc1["activation_id"],
        "final_pairs": dc1["pairs"],
        "decisions_map": decisions_map, "decisions_closure": decisions_cl,
        "events": len(store.read_events()),
    }


# ---------------------------------------------------------------------------
# Scenario B: late closure after departure, segmented method + shift change
# ---------------------------------------------------------------------------

def run_late_shift(out: Path, env: dict, rep: Reporter) -> dict:
    rep.section("场景二 · 闭口通知在来客出发后才到：分段启用（选定办法）+ 换班 + 等待与拦截")
    d = out / "late"
    store = RegistryStore(d / "state")
    clock = ScriptedClock("2026-12-08T17:00:00")
    desk = OnSiteConsole(store, now=clock)

    s1 = world.shift_day()
    desk.start_shift(s1, world.resources_day(s1.shift_id),
                     actor="LIN-DA", at="2026-12-08T17:00:00")
    desk.ingest_basis(env["bases"]["base"]["path"], at="2026-12-08T17:01:00")
    base_id = env["bases"]["base"]["doc"]["basis_id"]

    # Old paper for the wheelchair visitor (printed 17:05 from base map).
    paper_dir = d / "old_paper"
    paper_dir.mkdir(parents=True, exist_ok=True)
    paper_copy = paper_dir / "guide_HeJing_west_1705.txt"
    paper_copy.write_text(env["old_paper_txt"].read_text(encoding="utf-8"),
                          encoding="utf-8")

    # 17:32 intake + 17:33 whole west commitment (matches the paper).
    clock.set("2026-12-08T17:32:00")
    v301 = Visitor("V301", "何静", "wheelchair")
    t301 = desk.intake(
        v301, "letter_a", "A-101", actor="CHEN-XIAO",
        paper_ref={"artifact": str(paper_copy), "printed_at": "2026-12-08T17:05:00",
                   "basis_id": base_id},
        at="2026-12-08T17:32:00")
    act301 = desk.serve(t301.ticket_id, policy="whole", actor="CHEN-XIAO",
                        at="2026-12-08T17:33:00")
    write_pass_file(d / "passes", f"{t301.ticket_id}_1_west_promised", act301)
    rep.add(f"  17:33 {t301.ticket_id} 何静（轮椅）已按旧纸同版依据承诺西廊整段"
            f" {act301.activation_id}，WC-01 借出")

    # Normal ticket processed before the notice too.
    clock.set("2026-12-08T17:35:00")
    v302 = Visitor("V302", "周明", "ambulatory")
    t302 = desk.intake(v302, "letter_b", "B-202", actor="CHEN-XIAO",
                       at="2026-12-08T17:35:00")
    act302 = desk.serve(t302.ticket_id, policy="whole", actor="CHEN-XIAO",
                        at="2026-12-08T17:36:00")
    write_pass_file(d / "passes", f"{t302.ticket_id}_stairs", act302)

    # The visitor departs with the paper at 17:40.
    desk.visitor_event(t301.ticket_id, "visitor_departed_with_paper",
                       actor="SIM-ENTRY",
                       detail={"at": "2026-12-08T17:40:00", "carries": "旧纸西廊指引"},
                       at="2026-12-08T17:40:00")
    rep.add("  17:40 何静带着 17:05 出的旧纸出发（模拟时间线）")

    # 17:50 the closure notice arrives AFTER departure.
    clock.set("2026-12-08T17:50:00")
    notice = world.west_half_notice("CL-3001", issued_at="2026-12-08T17:50:00")
    desk.ingest_notice(notice, actor="GUO-AN", at="2026-12-08T17:50:00")
    rep.add(f"  17:50 闭口消息 {notice.notice_id} 才到：{notice.reason}")

    # A forged notice from an off-duty/unknown actor is really rejected.
    from service_desk.model import ClosureNotice
    fake = ClosureNotice("CL-FAKE", "STRANGER", "不明人员",
                         "2026-12-08T17:51:00", s1.shift_id, "伪造封锁", [])
    forged_blocked = False
    try:
        desk.ingest_notice(fake, actor="STRANGER", at="2026-12-08T17:51:00")
    except AuthorityError as exc:
        forged_blocked = True
        rep.add(f"  17:51 无权限封闭通知被控制台拦下并记审计：{exc}")
    rep.check(forged_blocked, "非值班封闭权限者提交的通知被真实拒绝（审计事件留痕）")

    # The paper's exact west route cannot be force-activated now.
    paper_denied = False
    try:
        desk.force_paper_route(t301.ticket_id, world.WEST_PAPER_PAIRS,
                              actor="CHEN-XIAO", at="2026-12-08T17:52:00",
                              paper_label="何静携带的 17:05 旧纸")
    except ActivationRefused as exc:
        paper_denied = True
        rep.add(f"  17:52 试图按旧纸西廊段放行被拒：{exc}")
    rep.check(paper_denied, "来客携带的旧纸不能决定放行；封闭段强激被守卫拦下")

    # Chosen method: segmented activation around confirmed-open east segments.
    clock.set("2026-12-08T17:53:00")
    dec301 = desk.reconcile_ticket(t301.ticket_id, policy="segmented",
                                   actor="CHEN-XIAO", at="2026-12-08T17:53:00")
    seg_act = store.get_activation(dec301["activation_id"])
    write_pass_file(d / "passes", f"{t301.ticket_id}_segmented_east", seg_act)
    rep.add(f"  17:53 分段启用：撤销旧整段 {dec301['old_activation_id']}，"
            f"新建分段激活 {seg_act.activation_id}，共 {len(seg_act.segments)} 段；"
            f"第 1 段 {seg_act.segments[0].segment_id} 即时启用")
    for s in seg_act.segments:
        rep.add(f"      段{s.seq} {s.segment_id} [{s.status}] {s.label} token={s.token}")
    rep.check(dec301["action"] == "reactivated" and seg_act.method == "segmented"
              and seg_act.pairs == world.EAST_ROUTE_PAIRS,
              "选定办法（分段启用）：围绕确认开放的东廊四段逐段真实启用")
    rep.check(all(s.edge["step_free"] for s in seg_act.segments),
              "分段路线每一段都是无阶通道")

    # Same closure message processed for the normal ticket.
    dec302 = desk.reconcile_ticket(t302.ticket_id, policy="whole",
                                   actor="CHEN-XIAO", at="2026-12-08T17:55:00")
    rep.add(f"  17:55 同一闭口消息处理普通单 {t302.ticket_id}：决定 {dec302['action']}"
            f"（其楼梯近路不经过西廊半段）")
    rep.check(dec302["action"] == "kept", "同一封闭消息下普通单的承诺路线仍可兑现")
    desk.complete_activation(act302.activation_id, actor="CHEN-XIAO",
                             at="2026-12-08T17:59:00")

    # First checkpoint before hand-over.
    desk.check_in_segment(seg_act.activation_id, seg_act.segments[0].segment_id,
                          actor="CHEN-XIAO", at="2026-12-08T17:58:00")

    # ---- shift change at 18:00 ------------------------------------------
    clock.set("2026-12-08T18:00:00")
    desk.update_resource("ESC-01", status=RES_OFF_DUTY, actor="LIN-DA",
                         at="2026-12-08T18:00:00")
    s2 = world.shift_evening()
    handover = desk.handover(s2, world.resources_evening_additions(s2.shift_id),
                             actor="LIN-DA", at="2026-12-08T18:00:00")
    rep.add("  18:00 换班交接快照：")
    rep.add("    " + rep.kv(handover).replace("\n", "\n    "))

    # Fresh process/console over the SAME registry directory.
    store2 = RegistryStore(d / "state")
    desk2 = OnSiteConsole(store2, now=ScriptedClock("2026-12-08T18:01:00"))
    cur_shift = store2.current_shift()
    cur_doc = desk2.current_doc()
    reloaded_t301 = store2.get_ticket(t301.ticket_id)
    reloaded_act = reloaded_t301.current_activation(
        {a.activation_id: a for a in store2.activations()})
    rep.check(cur_shift.shift_id == s2.shift_id and cur_shift.officer_id == "WANG-AN",
              "换班后新控制台从注册表读到晚班值班长")
    rep.check(cur_doc["basis_id"] == base_id, "路线依据版本跨班依旧有效（内容寻址，不随班变）")
    rep.check(reloaded_act.activation_id == seg_act.activation_id
              and reloaded_act.status == "active"
              and reloaded_act.segments[0].status == "completed",
              "换班前已启用的分段激活与第 1 段签到跨班依旧有效，未被作废或重印")
    rep.check(store2.get_notice("CL-3001").status == "active",
              "值班封闭通知跨班继续有效（现场封锁不因换班解除）")
    rep.check(store2.get_resource("WC-01").assigned_ticket == t301.ticket_id,
              "当班设备占用记录跨班延续（WC-01 仍在何静手上）")

    # New-shift clerk continues the segmented flow -- strictly chronological.
    seg2 = desk2.activate_next_segment(seg_act.activation_id, actor="SUN-YUE",
                                        at="2026-12-08T18:02:00")

    # 18:03 rollator visitor served promptly (RW-01 free).
    v303 = Visitor("V303", "吴桂英", "rollator")
    t303 = desk2.intake(v303, "letter_a", "A-101", actor="SUN-YUE",
                        at="2026-12-08T18:03:00")
    act303 = desk2.serve(t303.ticket_id, policy="whole", actor="SUN-YUE",
                         at="2026-12-08T18:04:00")
    write_pass_file(d / "passes", f"{t303.ticket_id}_rollator", act303)
    rep.add(f"  18:03 {t303.ticket_id} 吴桂英（助行器）：RW-01 可用，"
            f"整段东廊激活 {act303.activation_id}")

    # 18:05 wheelchair visitor takes WC-02.
    v304 = Visitor("V304", "许秀兰", "wheelchair")
    t304 = desk2.intake(v304, "letter_a", "A-101", actor="SUN-YUE",
                        at="2026-12-08T18:05:00")
    act304 = desk2.serve(t304.ticket_id, policy="whole", actor="SUN-YUE",
                         at="2026-12-08T18:06:00")
    write_pass_file(d / "passes", f"{t304.ticket_id}_wheelchair", act304)
    rep.add(f"  18:05 {t304.ticket_id} 许秀兰（轮椅）：WC-02 可用，"
            f"激活 {act304.activation_id}")

    # 18:08 second segment checked in at the east-north checkpoint.
    desk2.check_in_segment(seg_act.activation_id, seg2.segment_id,
                           actor="SUN-YUE", at="2026-12-08T18:08:00")

    # 18:08 assisted visitor arrives: both wheelchairs are now assigned
    # (WC-01 to 何静 until her last segment at 18:25, WC-02 to 许秀兰 until
    # 18:20) -> the console opens a valid wait-for-transfer ticket.
    v305 = Visitor("V305", "冯德海", "assisted")
    t305 = desk2.intake(v305, "letter_a", "A-101", actor="SUN-YUE",
                        at="2026-12-08T18:08:00")
    wait_res = desk2.serve(t305.ticket_id, policy="whole", actor="SUN-YUE",
                           at="2026-12-08T18:08:00")
    t305_waiting = store2.get_ticket(t305.ticket_id)
    rep.add(f"  18:08 {t305.ticket_id} 冯德海（轮椅+需护送）：两台轮椅均在单上"
            f"（WC-01→何静、WC-02→许秀兰），控制台开有效等待单 "
            f"{wait_res.wait_id}（队列 {wait_res.queue_seq}，原因 {wait_res.reason}）")
    rep.check(isinstance(wait_res, WaitOrder) and t305_waiting.status == "waiting"
              and t305_waiting.wait.wait_id == wait_res.wait_id,
              "无当班设备时不开空头通行凭证，而是开一张持久化的等待转护送有效单")

    # 18:10 third segment enabled; 18:12 an ineligible ticket is blocked.
    seg3 = desk2.activate_next_segment(seg_act.activation_id, actor="SUN-YUE",
                                        at="2026-12-08T18:10:00")
    v308 = Visitor("V308", "钱多多", "ambulatory")
    t306 = desk2.intake(v308, "letter_a", "A-999", actor="SUN-YUE",
                        at="2026-12-08T18:12:00",
                        note="来人报了一个任何已交付信件都没有的活动号")
    blocked_serve = False
    try:
        desk2.serve(t306.ticket_id, actor="SUN-YUE", at="2026-12-08T18:12:00")
    except Exception:  # ConsoleError: blocked ticket cannot be served
        blocked_serve = True
    rep.add(f"  18:12 {t306.ticket_id} 钱多多（活动号 A-999 无依据）："
            f"intake 即记为 blocked：{t306.block_reason}；再次 serve 被拒={blocked_serve}")
    rep.check(t306.status == "blocked" and t306.block_reason and blocked_serve,
              "不符合条件的单被真实拦下：注册表留 blocked 记录，不激活、不出凭证")

    # 18:15 rollator visitor finishes and returns RW-01.
    desk2.complete_activation(act303.activation_id, actor="SUN-YUE",
                              at="2026-12-08T18:15:00")
    # 18:16 third segment checked in.
    desk2.check_in_segment(seg_act.activation_id, seg3.segment_id,
                           actor="SUN-YUE", at="2026-12-08T18:16:00")
    # 18:18 fourth (last) segment enabled.
    seg4 = desk2.activate_next_segment(seg_act.activation_id, actor="SUN-YUE",
                                       at="2026-12-08T18:18:00")
    # 18:20 wheelchair visitor finishes and returns WC-02.
    desk2.complete_activation(act304.activation_id, actor="SUN-YUE",
                              at="2026-12-08T18:20:00")
    # 18:25 last segment checked in -> 何静 journey complete -> WC-01 returns.
    desk2.check_in_segment(seg_act.activation_id, seg4.segment_id,
                           actor="SUN-YUE", at="2026-12-08T18:25:00")
    final_seg_act = store2.get_activation(seg_act.activation_id)
    rep.check(final_seg_act.status == "completed"
              and all(s.status == "completed" for s in final_seg_act.segments),
              "何静的四段分段通行全部签到完成（18:25 到会场）")
    rep.check(store2.get_resource("WC-01").status == "available"
              and store2.get_resource("WC-02").status == "available",
              "行程完成后两台轮椅归还，重新进入当班可用池")

    # 18:26 the qualified waiting arrival is accepted (right survives shift).
    fulfilled = desk2.serve(t305.ticket_id, policy="whole", actor="SUN-YUE",
                            at="2026-12-08T18:26:00")
    write_pass_file(d / "passes", f"{t305.ticket_id}_wait_fulfilled", fulfilled)
    t305_reloaded = store2.get_ticket(t305.ticket_id)
    rep.add(f"  18:26 等待单 {t305_reloaded.wait.wait_id} 兑现：新激活 "
            f"{fulfilled.activation_id} 资源 {fulfilled.resource_ids}；"
            f"等待 {t305_reloaded.wait.wait_minutes} 分钟"
            f"（18:08 开单，跨 18:00 换班，队列权利未失效）")
    rep.check(isinstance(fulfilled, type(seg_act)) and fulfilled.pairs == world.EAST_ROUTE_PAIRS,
              "已合格到场者保有随后受理权利：等待单转为真实东廊激活")
    rep.check(t305_reloaded.wait.status == "fulfilled"
              and t305_reloaded.wait.wait_minutes == 18.0
              and set(fulfilled.resource_ids) == {"WC-01", "ESC-02"},
              "等待最久的冯德海跨班多等 18 分钟，换班后由晚班轮椅+护送员兑现")
    desk2.complete_activation(fulfilled.activation_id, actor="SUN-YUE",
                              at="2026-12-08T18:40:00")

    # Final live roster + audit summary.
    (d / "roster.md").write_text(store2.roster_markdown(), encoding="utf-8")
    rows = store2.roster_rows()
    (d / "roster.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    events = store2.read_events()
    kinds = {}
    for e in events:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    rep.add(f"  最终实时名单 {len(rows)} 行 → {d/'roster.md'}")
    rep.add(f"  追加式事件日志 {len(events)} 条，事件类型计数：{rep.kv(kinds)}")
    rep.check(any(e["kind"] == "shift_handover" for e in events)
             and any(e["kind"] == "notice_rejected" for e in events)
             and any(e["kind"] == "paper_activation_denied" for e in events)
             and any(e["kind"] == "wait_ticket_opened" for e in events),
             "换班/拒通知/拒旧纸/等待单等关键动作全部进入不可变事件日志")

    return {
        "dir": str(d),
        "segmented_ticket": t301.ticket_id,
        "normal_ticket": t302.ticket_id,
        "wait_ticket": t305.ticket_id,
        "blocked_ticket": t306.ticket_id,
        "wait_minutes": store2.get_ticket(t305.ticket_id).wait.wait_minutes,
        "roster_rows": rows,
        "event_kinds": kinds,
    }


# ---------------------------------------------------------------------------
# Scenario C: the alternative walk-through whole-segment method
# ---------------------------------------------------------------------------

def run_walkthrough(out: Path, env: dict, rep: Reporter) -> dict:
    rep.section("场景三 · 另一种无阶办法：在场人走查后的整段安排（复核认证）")
    d = out / "walkthrough"
    store = RegistryStore(d / "state")
    desk = OnSiteConsole(store, now=ScriptedClock("2026-12-08T17:00:00"))
    s1 = world.shift_day()
    desk.start_shift(s1, world.resources_day(s1.shift_id),
                     actor="LIN-DA", at="2026-12-08T17:00:00")
    desk.ingest_basis(env["bases"]["base"]["path"], at="2026-12-08T17:01:00")

    t = desk.intake(Visitor("V-W1", "纪言", "wheelchair"), "letter_a", "A-101",
                    actor="CHEN-XIAO", at="2026-12-08T17:20:00")
    desk.ingest_notice(world.west_half_notice("CL-W1", issued_at="2026-12-08T17:40:00"),
                       actor="GUO-AN", at="2026-12-08T17:40:00")

    need_review = False
    try:
        desk.serve(t.ticket_id, policy="walkthrough", actor="CHEN-XIAO",
                   at="2026-12-08T17:41:00")
    except ReviewRequiredError:
        need_review = True
    rep.check(need_review, "走查整段策略在缺少复核走查单时拒绝直接激活")

    bad_review = False
    wt_bad = Walkthrough("WT-BAD", t.ticket_id, s1.shift_id, "CHEN-XIAO",
                         "陈晓（服务台员）", "2026-12-08T17:42:00",
                         ["CHEN-XIAO"], world.WEST_PAPER_PAIRS, "certify")
    try:
        desk.submit_walkthrough(wt_bad, actor="CHEN-XIAO", at="2026-12-08T17:42:00")
    except AuthorityError:
        bad_review = True
    rep.check(bad_review, "服务台员没有现场复核权限，其走查认证被真实拒绝")

    wt = Walkthrough(
        "WT-001", t.ticket_id, s1.shift_id, "LIN-DA",
        "林达（值班长）", "2026-12-08T17:45:00",
        ["LIN-DA", "CHEN-XIAO", "MA-ESC"],
        world.WEST_PAPER_PAIRS + world.EAST_ROUTE_PAIRS, "certify",
        note="在场人等走查：西廊南半段围挡边界确认；东廊北段/南段四段畅通，"
             "安排护送员在 lobby、east_a 检查点接应，整段按东廊安排。")
    desk.submit_walkthrough(wt, actor="LIN-DA", at="2026-12-08T17:45:00")
    act = desk.serve(t.ticket_id, policy="walkthrough", walkthrough_id="WT-001",
                     actor="LIN-DA", at="2026-12-08T17:46:00")
    write_pass_file(d / "passes", f"{t.ticket_id}_walkthrough_whole", act)
    rep.add(f"  17:46 复核认证后整段激活 {act.activation_id}（method={act.method}，"
            f"walkthrough={act.walkthrough_id}）路线 {act.pairs}，"
            f"设备 {act.resource_ids}")
    rep.check(act.method == "walkthrough" and act.walkthrough_id == "WT-001"
              and act.pairs == world.EAST_ROUTE_PAIRS,
              "办法二落地：在场走查 + 值班长复核权限 → 东廊整段一次性认证启用")
    (d / "roster.md").write_text(store.roster_markdown(), encoding="utf-8")
    return {"dir": str(d), "ticket": t.ticket_id, "activation": act.activation_id}


# ---------------------------------------------------------------------------
# Bridge to the attached issue1420 one-way example through the same policy
# ---------------------------------------------------------------------------

def run_attached_bridge(out: Path, rep: Reporter) -> dict:
    rep.section("场景四 · 控制台策略复核附带的 issue1420 单向走廊例（与工作树核验同一份材料）")
    root = out / "attached"
    fx_dir = root / "fixtures"
    station_dir = root / "station"
    write_fixtures(fx_dir)
    write_station(station_dir)
    result = {}
    with SupplyStation(station_dir, root / "requests.log") as st:
        for key, fxname, variant in [
            ("base", "issue.json", "map_a-base"),
            ("rev", "issue_revised_map.json", "map_a-revised"),
        ]:
            ed = seal_issue(load_mailbox(fx_dir / fxname),
                            root / f"edition_{key}", base_url=st.base_url)
            doc = basis_mod.build_route_basis(
                ed, map_variant=variant,
                checkpoints=["gate", "lobby", "east_corridor", "west_corridor", "venue"])
            basis_mod.verify_basis(doc)
            cert = next(c for c in doc["certificates"]
                        if c["letter_id"] == "letter_a"
                        and c["event_number"] == "A-101"
                        and c["mode"] == routing.STEP_FREE)
            result[key] = {"basis_id": doc["basis_id"], "pairs": cert["route"]["pairs"]}
            rep.add(f"  {variant}: {doc['basis_id']} 无障碍路线 {cert['route']['pairs']}")

    base_pairs = result["base"]["pairs"]
    rev_pairs = result["rev"]["pairs"]
    rep.check(["lobby", "west_corridor"] in base_pairs
             and ["west_corridor", "venue"] in base_pairs,
             "原始材料 base 依据签出西廊绕行（工作树核验结论一致）")
    rep.check(["lobby", "west_corridor"] not in rev_pairs
             and ["east_corridor", "venue"] in rev_pairs,
             "原始材料修订（西廊单向）依据签出东廊（directed_walk 例的同一断言）")

    # Console policy: a v1 west activation is no longer valid against v2 basis.
    from reading_room.edition import load_edition
    ed_rev = load_edition(root / "edition_rev")
    doc_rev = basis_mod.build_route_basis(ed_rev, map_variant="map_a-revised")
    cert_rev = next(c for c in doc_rev["certificates"]
                    if c["letter_id"] == "letter_a" and c["event_number"] == "A-101"
                    and c["mode"] == routing.STEP_FREE)
    fake_act_route = {"pairs": base_pairs}
    valid, reasons = route_still_activated(fake_act_route, doc_rev, cert_rev, [])
    rep.check(not valid and any("not supported" in r for r in reasons),
              f"控制台复核：v1 西廊激活对照 v2 依据失效（{reasons[0] if reasons else ''}）")

    ed_base = load_edition(root / "edition_base")
    doc_base = basis_mod.build_route_basis(ed_base, map_variant="map_a-base")
    cert_base = next(c for c in doc_base["certificates"]
                     if c["letter_id"] == "letter_a" and c["event_number"] == "A-101"
                     and c["mode"] == routing.STEP_FREE)
    west_closure = ClosureNotice(
        "CL-ATTACHED", "LIN-DA", "值班长", "2026-12-08T17:05:00", "S1",
        "原例西廊封闭半段",
        blocks=[EdgeRef("lobby", "west_corridor", "both", "前厅至西廊"),
                EdgeRef("west_corridor", "venue", "both", "西廊至会场")])
    planned = plan_with_closures(doc_base, cert_base, [west_closure])
    pairs = [[s.edge.u, s.edge.v] for s in planned.steps]
    rep.check(pairs == [["gate", "lobby"], ["lobby", "east_corridor"],
                        ["east_corridor", "venue"]],
              f"控制台叠加西廊封闭后，在原始 issue1420 图上同样改激活东廊：{pairs}")
    (out / "attached" / "bridge_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_demo(out: Path) -> dict:
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    rep = Reporter()
    rep.section("服务台 × 到场控制台 · 端到端回放（纯标准库，确定性脚本时钟）")
    env = prepare_world(out, rep)
    fid = run_fidelity(out, env, rep)
    late = run_late_shift(out, env, rep)
    wt = run_walkthrough(out, env, rep)
    bridge = run_attached_bridge(out, rep)

    rep.section("汇总")
    rep.add(f"  断言通过 {rep.checks - len(rep.failures)}/{rep.checks}")
    if rep.failures:
        rep.add("  失败项：")
        for f in rep.failures:
            rep.add(f"    - {f}")
    summary = {
        "checks": rep.checks,
        "passed": rep.checks - len(rep.failures),
        "failures": rep.failures,
        "fidelity": {k: v for k, v in fid.items() if k != "roster_rows"},
        "late": {k: v for k, v in late.items() if k != "roster_rows"},
        "walkthrough": wt,
        "attached_bridge": bridge,
        "output_dir": str(out),
    }
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")
    (out / "TRANSCRIPT.txt").write_text("\n".join(rep.lines) + "\n",
                                        encoding="utf-8")
    return summary


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    out = Path(argv[0]) if argv else DEFAULT_OUT
    summary = run_demo(out)
    print(f"\n产物目录：{out}")
    print(f"转录：{out/'TRANSCRIPT.txt'}")
    print(f"机器摘要：{out/'summary.json'}")
    return 0 if not summary["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
