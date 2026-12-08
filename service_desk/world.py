"""Deterministic simulated-venue world for the service-desk replay.

This is the venue behind the "模拟入口": the same wire-map model as the
reading room (``reading_room.wire``) but with each corridor split into two
halves so a real "half corridor closed" notice has a precise edge scope and the
segmented policy has meaningful checkpoints.  The base map mirrors the
attached one-way example's rule (the west approach edge becomes a one-way
reverse in the revised variant); the attached ``issue1420`` fixtures are
exercised separately by ``tools/desk_demo.py`` and the worktree check.
"""

from __future__ import annotations

import json
from pathlib import Path

from reading_room.fixtures import make_png

DESK_ISSUE = "issue1420-desk"

NODE_LABELS = {
    "gate": "到达门（模拟入口）",
    "lobby": "前厅（服务台）",
    "east_a": "东廊北段",
    "east_b": "东廊南段",
    "west_a": "西廊北段",
    "west_b": "西廊南段",
    "venue": "会场（报告厅）",
}

#: Checkpoint order used for human-readable segment labels.
CHECKPOINT_NODES = ["gate", "lobby", "east_a", "east_b", "west_a", "west_b", "venue"]

#: The closed "west south half" -- the opening question's 半条走廊.
WEST_HALF_BLOCKS = [
    {"u": "west_a", "v": "west_b", "scope": "both",
     "label": "西廊南北分界至西廊南段"},
    {"u": "west_b", "v": "venue", "scope": "both",
     "label": "西廊南段坡道入会场"},
]
WEST_PAPER_PAIRS = [
    ["gate", "lobby"], ["lobby", "west_a"], ["west_a", "west_b"],
    ["west_b", "venue"],
]
EAST_ROUTE_PAIRS = [
    ["gate", "lobby"], ["lobby", "east_a"], ["east_a", "east_b"],
    ["east_b", "venue"],
]


def _asset(asset_id: str, url: str, alt: str) -> dict:
    return {
        "asset_id": asset_id,
        "kind": "public",
        "role": "map",
        "alt": alt,
        "media_type": "image/png",
        "url": url,
    }


def desk_text_directions() -> dict:
    """Reliable, longer, fully step-free eastern route (both letters share)."""
    return {
        "label": "letter_text",
        "notes": ["随信文字方向：沿东廊南北两段步行至会场，路程较长但全程平层。"],
        "edges": [
            {"u": "gate", "v": "lobby", "access": "corridor", "weight": 2,
             "note": "模拟入口至前厅"},
            {"u": "lobby", "v": "east_a", "access": "corridor", "weight": 2,
             "note": "前厅转东廊北段"},
            {"u": "east_a", "v": "east_b", "access": "corridor", "weight": 2,
             "note": "东廊北段至南段"},
            {"u": "east_b", "v": "venue", "access": "corridor", "weight": 2,
             "note": "东廊南段至会场"},
        ],
    }


def desk_common_map_description() -> dict:
    """Shared map: short approach plus the only stair shortcut."""
    return {
        "label": "common_map",
        "notes": ["公共图：前厅有经楼梯直达会场的近路（仅公共图标出）。"],
        "edges": [
            {"u": "gate", "v": "lobby", "access": "corridor", "weight": 1,
             "note": "入口至前厅短廊"},
            {"u": "lobby", "v": "venue", "access": "stairs", "weight": 1,
             "note": "前厅经楼梯直达会场（仅公共图标注的近路）"},
        ],
    }


def desk_map_description_base() -> dict:
    """Letter A map v1: organiser step-free west detour via both halves."""
    return {
        "label": "letter_a:map",
        "notes": [
            "随信地图：轮椅请由入口缓坡经前厅转西廊北段，穿西廊南段，"
            "经西廊坡道入会场。",
            "此无障碍绕行信息仅见于随信地图及本说明。",
        ],
        "edges": [
            {"u": "gate", "v": "lobby", "access": "ramp", "weight": 1,
             "note": "入口缓坡"},
            {"u": "lobby", "v": "west_a", "access": "corridor", "weight": 1,
             "note": "前厅转西廊北段"},
            {"u": "west_a", "v": "west_b", "access": "corridor", "weight": 1,
             "note": "西廊北段至南段"},
            {"u": "west_b", "v": "venue", "access": "ramp", "weight": 1,
             "note": "西廊南段坡道入会场（无障碍绕行）"},
        ],
    }


def desk_map_description_revised() -> dict:
    """Letter A map v2: the lobby<->west_north edge is one-way back."""
    return {
        "label": "letter_a:map:revised",
        "notes": [
            "随信地图（修订）：西廊北段与前厅之间现为单向，只能由西廊返回前厅，"
            "不能从前厅进入西廊。",
            "轮椅请改走东廊两段平层通道。",
        ],
        "edges": [
            {"u": "gate", "v": "lobby", "access": "ramp", "weight": 1,
             "note": "入口缓坡"},
            {"u": "west_a", "v": "lobby", "access": "corridor", "weight": 1,
             "one_way": True, "note": "西廊北段→前厅单向"},
            {"u": "west_a", "v": "west_b", "access": "corridor", "weight": 1,
             "note": "西廊北段至南段"},
            {"u": "west_b", "v": "venue", "access": "ramp", "weight": 1,
             "note": "西廊南段坡道入会场"},
        ],
    }


def build_desk_mailbox(revised_map: bool = False) -> dict:
    map_url = (
        f"/public/{DESK_ISSUE}/map_desk_a_revised.png" if revised_map
        else f"/public/{DESK_ISSUE}/map_desk_a.png"
    )
    map_desc = (desk_map_description_revised() if revised_map
                else desk_map_description_base())
    letter_a = {
        "letter_id": "letter_a",
        "subscriber": "读者甲（模拟）",
        "title": "讲座通知 · 甲（模拟场馆图）",
        "body_text": (
            "尊敬的读者甲：现邀请您参加本期讲座。请凭活动号 A-101 选择场次，"
            "并于模拟入口按控制台激活的通行指引入场。随信附场馆地图一张。"
        ),
        "arrival_gate": "gate",
        "events": [
            {
                "event_number": "A-101",
                "title": "城市步行与无障碍设计（模拟场）",
                "venue": "会场（报告厅）",
                "venue_node": "venue",
                "note": "18:30 入场，19:00 开讲。",
            }
        ],
        "directions": desk_text_directions(),
        "assets": [],
        "letter_map": {
            **_asset("map_desk_a", map_url,
                     "随信地图（修订·西廊单向）" if revised_map else "随信地图（西廊绕行）"),
            "description": map_desc,
        },
    }

    letter_b = {
        "letter_id": "letter_b",
        "subscriber": "读者乙（模拟）",
        "title": "讲座通知 · 乙（仅地址与文字方向）",
        "body_text": "尊敬的读者乙：本信无随信地图，请按文字方向（东廊平层）入场。",
        "arrival_gate": "gate",
        "events": [
            {
                "event_number": "B-202",
                "title": "港口史话（模拟场）",
                "venue": "会场（报告厅）",
                "venue_node": "venue",
                "note": "20:00 入场，20:30 开讲。",
            }
        ],
        "directions": desk_text_directions(),
        "assets": [],
    }
    return {
        "issue": DESK_ISSUE,
        "node_labels": NODE_LABELS,
        "common_map": {
            **_asset("common_map_desk", f"/public/{DESK_ISSUE}/common_map.png",
                     "模拟场馆公共图"),
            "description": desk_common_map_description(),
        },
        "letters": [letter_a, letter_b],
    }


def desk_station_images() -> dict[str, bytes]:
    return {
        f"/public/{DESK_ISSUE}/common_map.png": make_png(64, 48, (30, 90, 160)),
        f"/public/{DESK_ISSUE}/map_desk_a.png": make_png(64, 48, (40, 140, 70)),
        f"/public/{DESK_ISSUE}/map_desk_a_revised.png": make_png(64, 48, (40, 110, 90)),
    }


def write_desk_station(root) -> Path:
    root = Path(root)
    for url_path, data in desk_station_images().items():
        disk = root / url_path.lstrip("/")
        disk.parent.mkdir(parents=True, exist_ok=True)
        disk.write_bytes(data)
    return root


def write_desk_fixtures(fixtures_dir) -> dict[str, Path]:
    fixtures_dir = Path(fixtures_dir)
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    base = build_desk_mailbox(revised_map=False)
    p = fixtures_dir / "issue_desk.json"
    p.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    paths["issue_desk"] = p
    rev = build_desk_mailbox(revised_map=True)
    p2 = fixtures_dir / "issue_desk_revised_map.json"
    p2.write_text(json.dumps(rev, ensure_ascii=False, indent=2), encoding="utf-8")
    paths["issue_desk_revised"] = p2
    return paths


# ---------------------------------------------------------------------------
# Duty data factories (shifts / devices / people)
# ---------------------------------------------------------------------------

def shift_day():
    from .model import Shift
    return Shift(
        shift_id="S1-20261208-DAY",
        label="白班 17:00–18:00",
        starts_at="2026-12-08T17:00:00",
        ends_at="2026-12-08T18:00:00",
        officer_id="LIN-DA", officer_name="林达（值班长·现场复核权限）",
        clerk_id="CHEN-XIAO", clerk_name="陈晓（服务台员）",
        duty_personnel=["LIN-DA", "CHEN-XIAO", "GUO-AN", "MA-ESC"],
        closure_authorities=["LIN-DA", "GUO-AN"],
        review_authorities=["LIN-DA"],
    )


def shift_evening():
    from .model import Shift
    return Shift(
        shift_id="S2-20261208-EVE",
        label="晚班 18:00–22:00",
        starts_at="2026-12-08T18:00:00",
        ends_at="2026-12-08T22:00:00",
        officer_id="WANG-AN", officer_name="王岸（值班长·现场复核权限）",
        clerk_id="SUN-YUE", clerk_name="孙悦（服务台员）",
        duty_personnel=["WANG-AN", "SUN-YUE", "GUO-AN", "QIAN-ESC"],
        closure_authorities=["WANG-AN", "GUO-AN"],
        review_authorities=["WANG-AN"],
    )


def resources_day(shift_id: str = "S1-20261208-DAY"):
    from .model import AidResource
    return [
        AidResource("WC-01", "wheelchair", "当班轮椅 A", shift_id),
        AidResource("WC-02", "wheelchair", "当班轮椅 B", shift_id),
        AidResource("RW-01", "rollator", "当班助行器", shift_id),
        AidResource("ESC-01", "escort", "当班护送员 马峥", shift_id),
    ]


def resources_evening_additions(shift_id: str = "S2-20261208-EVE"):
    """Only the new-shift-only device/person; carried devices persist."""
    from .model import AidResource
    return [
        AidResource("ESC-02", "escort", "当班护送员 钱进", shift_id),
    ]


def west_half_notice(notice_id: str = "CL-001", issued_at: str =
                     "2026-12-08T17:50:00", shift_id: str =
                     "S1-20261208-DAY", issuer_id: str = "GUO-AN"):
    from .model import ClosureNotice, EdgeRef
    return ClosureNotice(
        notice_id=notice_id,
        issuer_id=issuer_id,
        issuer_name="安保 郭安（值班封闭通知）",
        issued_at=issued_at,
        shift_id=shift_id,
        reason="西廊南半段临时封闭：南段坡道检修，围挡占满 west_b 半条走廊",
        blocks=[EdgeRef(**b) for b in WEST_HALF_BLOCKS],
        segment_labels=["西廊南段（west_b 半条走廊）", "西廊南段坡道"],
        note="封闭范围以西廊南北分界为界；东廊各段不受影响。",
    )
