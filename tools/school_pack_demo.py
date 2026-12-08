#!/usr/bin/env python3
"""End-to-end demo of the school material-pack story.

Chosen route for the signed-but-disconnected class: **export a narrow,
certified static lesson pack** that the offline classroom may keep through
the class day.  The alternative (claiming interactively from a live
directory in a connected room) is demonstrated at the end as the connected
re-issue path.

The script writes every artefact under ``<out>/school_pack`` so each claim
can be inspected on disk:

  1. seal the issue and write the verifiable source ledger,
  2. show the byte-identical promo twins: the inline one is a real licensable
     picture, the subscriber one is only a substitute and is refused,
  3. a normal new school imports one picture from the real pack,
  4. fix the school and revoke only the licence -> the import result changes,
  5. keep the same picture but switch to a school authorised for other
     grades -> the same pack cannot bypass the authorisation,
  6. the certified static mini pack works on the class day and is refused as
     an expired copy the day after,
  7. the half-day-late licence is absent from the morning copy, then enters a
     newly issued pack once the paperwork completes; the morning copy never
     silently gains it.

Usage:  python3 tools/school_pack_demo.py [output-dir]
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reading_room import school_fixtures as sf
from reading_room.edition import seal_issue
from reading_room.fixtures import ensure_fixtures
from reading_room.licensing import (
    build_school_pack,
    source_ledger,
    verify_local_source,
)
from reading_room.school_pack import import_pack
from reading_room.supply import SupplyStation
from reading_room.wire import load_mailbox

ROOT = Path(__file__).resolve().parent.parent
ensure_fixtures(ROOT)

DAY = date(2026, 12, 8)
DAY_AFTER = date(2026, 12, 9)


def _hr(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main(argv) -> int:
    out = Path(argv[1]) if len(argv) > 1 else ROOT / "demo_out"
    work = out / "school_pack"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    station_root = work / "station"
    shutil.copytree(ROOT / "supply_station" / "assets", station_root)

    # ---- 1. seal and ledger ------------------------------------------------
    with SupplyStation(station_root, work / "requests.log") as st:
        edition = seal_issue(
            load_mailbox(ROOT / "fixtures" / "issue.json"),
            work / "edition",
            base_url=st.base_url,
        )
        seal_log = st.log.entries()
    assert all(e["path"].startswith("/public/") for e in seal_log)
    ledger = source_ledger(edition)
    (work / "source_ledger.json").write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _hr("1. 封刊与可核来源台账（source_ledger.json）")
    for rec in ledger["assets"]:
        flag = "可用真实素材" if rec["usable"] else "不可授权（替代来源）"
        print(f"  [{flag}] {rec['asset_key']:<24} provenance={rec['provenance']}"
              + (f"  reason={rec['reason']}" if rec["reason"] else ""))

    # ---- 2. same look, different source -----------------------------------
    _hr("2. 同貌图片：内嵌可授权，订阅者替代图被拒")
    inline = verify_local_source(edition, sf.KEY_INLINE_PROMO)
    twin = verify_local_source(edition, sf.KEY_TWIN_SUBSTITUTE)
    print(f"  内嵌 promo_a：usable={inline['usable']} sha256={inline['sealed_sha256'][:16]}…")
    print(f"  订阅 promo_b：usable={twin['usable']} reason={twin['reason']}")
    assert inline["usable"] and not twin["usable"]

    catalog = sf.build_catalog()
    catalog.write(work / "catalog_morning.json")

    # ---- 3. normal new school imports one picture -------------------------
    _hr("3. 正常新学校（伊和中学，初二，pptx-v2024）从真实包导入")
    pack_dir = work / "pack_yihe"
    build_school_pack(
        edition, sf.grants_for_full_pack(), pack_dir,
        pack_id="pack-yihe-001", catalog=catalog,
    )
    yihe = sf.profile(sf.school_yihe_contract("G-1001", "G-1002"), 8, sf.FMT_MODERN)
    report = import_pack(pack_dir, yihe, work / "import_yihe",
                         catalog=catalog, day=DAY)
    print(f"  导入：{report.imported_asset_ids()}")
    print(f"  拒绝：{[d['code'] for d in report.denied] or '无'}")
    assert set(report.imported_asset_ids()) == {"a_shared", "promo_a"}

    # ---- 4. fixed school, change only the licence --------------------------
    _hr("4. 固定学校，仅撤销 G-1001 -> 导入结果改变")
    catalog.revoke("G-1001", DAY.isoformat(), "许可人撤回内嵌图教学使用权")
    catalog.write(work / "catalog_revoked.json")
    report_rev = import_pack(pack_dir, yihe, work / "import_yihe_revoked",
                             catalog=catalog, day=DAY)
    print(f"  撤销后导入：{report_rev.imported_asset_ids()}")
    print(f"  拒绝明细：{[(d['grant_id'], d['code']) for d in report_rev.denied]}")
    assert "promo_a" not in report_rev.imported_asset_ids()
    assert report_rev.imported_asset_ids() == ["a_shared"]

    # Re-issue a clean catalog for the remaining scenarios.
    catalog = sf.build_catalog()

    # ---- 5. same picture, different school/grade authorisation -------------
    _hr("5. 换目的端：北林附中仅高中授权，用同版包上初二课 -> 拒绝")
    beilin_junior = sf.profile(
        sf.school_beilin_contract("G-2001"), 8, sf.FMT_MODERN
    )
    report_beilin = import_pack(pack_dir, beilin_junior,
                                work / "import_beilin_junior",
                                catalog=catalog, day=DAY)
    print(f"  导入：{report_beilin.imported_asset_ids() or '无'}")
    for d in report_beilin.denied:
        print(f"  拒绝 {d['grant_id']}: {d['code']} - {d['reason']}")
    assert report_beilin.imported == []

    # ---- 6. certified static mini pack: day-of vs expired copy -------------
    _hr("6. 静态认证小课包：当天可用，次日作为过期副本拒绝")
    mini_dir = work / "pack_certified"
    build_school_pack(
        edition, [sf.grant_inline_promo_yihe()], mini_dir,
        pack_id="pack-certified-001", certified=True, catalog=catalog,
        only_grant_ids=["G-1001"],
    )
    on_day = import_pack(mini_dir, yihe, work / "class_on_day",
                         catalog=catalog, day=DAY)
    print(f"  上课当天导入：{on_day.imported_asset_ids()}（应含 promo_a）")
    next_day = import_pack(mini_dir, yihe, work / "class_next_day",
                           catalog=catalog, day=DAY_AFTER)
    print(f"  次日再用同一副本：expired_pack={next_day.expired_pack}，"
          f"导入={next_day.imported_asset_ids() or '无'}")
    assert on_day.imported_asset_ids() == ["promo_a"]
    assert next_day.imported == [] and next_day.expired_pack

    # ---- 7. late licence ---------------------------------------------------
    _hr("7. 晚半天补全的许可：上午副本不含，下午重新领件才有")
    morning_dir = work / "pack_morning"
    build_school_pack(
        edition, sf.grants_for_full_pack(include_late=False), morning_dir,
        pack_id="pack-morning", certified=True,
        catalog=sf.build_catalog(include_late=False),
    )
    morning_ids = {a["asset_id"] for a in json.loads(
        (morning_dir / "manifest.json").read_text(encoding="utf-8"))["assets"]}
    print(f"  上午认证包含：{sorted(morning_ids)}（不含 a_only）")

    catalog_pm = sf.build_catalog(include_late=True)  # paperwork completes
    catalog_pm.write(work / "catalog_afternoon.json")
    afternoon_dir = work / "pack_afternoon"
    build_school_pack(
        edition, sf.grants_for_full_pack(include_late=True), afternoon_dir,
        pack_id="pack-afternoon", certified=False, catalog=catalog_pm,
    )
    yihe_pm = sf.profile(
        sf.school_yihe_contract("G-1001", "G-1002", "G-1003"), 8, sf.FMT_MODERN
    )
    pm_report = import_pack(afternoon_dir, yihe_pm, work / "import_afternoon",
                            catalog=catalog_pm, day=DAY)
    print(f"  下午重新领件导入：{pm_report.imported_asset_ids()}（应含 a_only）")
    # The morning copy never changes even after the licence exists.
    stale = import_pack(morning_dir, yihe_pm, work / "import_morning_copy_late",
                        catalog=catalog_pm, day=DAY_AFTER)
    print(f"  次日再打开上午副本：expired_pack={stale.expired_pack}，"
          f"仍未获得 a_only={('a_only' not in stale.imported_asset_ids())}")
    assert "a_only" in pm_report.imported_asset_ids()
    assert "a_only" not in stale.imported_asset_ids()

    _hr("全部断言通过")
    print(f"产物目录：{work}")
    print("  source_ledger.json        封刊侧可核来源/不可授权原因")
    print("  catalog_*.json             许可台账（撤销依据）")
    print("  pack_*/manifest.json       素材包清单与哈希")
    print("  import_*/import_report.json 备课侧导入结果与出处")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
