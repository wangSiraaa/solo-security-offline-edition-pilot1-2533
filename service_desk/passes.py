"""Pass / entrance-guidance rendering for activated routes.

A pass is the thing the visitor can actually use at the simulated entrance: it
carries the current basis version, the activation id and token, the concrete
step sequence (with one-way / stairs / access kinds), and for segmented
activations the per-checkpoint tokens.  It is generated from *live* activation
records -- never from the old paper the visitor happened to carry.
"""

from __future__ import annotations

import html

from reading_room import routing
from .model import PROFILE_LABELS, Activation, Ticket

KIND_CN = {
    "corridor": "走廊",
    "ramp": "坡道",
    "lift": "电梯",
    "level": "平层",
    "stairs": "楼梯",
    "stair": "楼梯",
    "steps": "楼梯",
}

METHOD_CN = {
    "whole": "整段一次启用",
    "segmented": "按确认开放段分段启用",
    "walkthrough": "在场走查后整段安排（复核认证）",
}


def _edge_line(index: int, edge: dict, labels: dict[str, str]) -> str:
    u, v = edge["u"], edge["v"]
    arrow = "→" if edge.get("one_way") else "↔"
    kind = "楼梯" if edge.get("step_free") is False or edge.get("access") in (
        "stairs", "stair", "steps") else KIND_CN.get(edge.get("access", ""),
                                                       edge.get("access", ""))
    note = f"（{edge.get('note')}）" if edge.get("note") else ""
    src = routing.SOURCE_LABELS.get(edge.get("source", ""), edge.get("source", ""))
    return (f"  {index}. {labels.get(u, u)} {arrow} {labels.get(v, v)} "
            f"[{kind}] 依据：{src}{note}")


def render_pass_text(ticket: Ticket, act: Activation, doc: dict,
                     *, issued_at: str, handover_at: str | None = None) -> str:
    labels = doc.get("node_labels", {})
    cert = next(
        (c for c in doc["certificates"] if c["cert_id"] == act.cert_id), None
    )
    out: list[str] = []
    out.append("=" * 70)
    out.append("模拟入口通行指引（到场控制台实际激活凭证）")
    out.append("=" * 70)
    out.append(f"通行令牌：{act.token}    激活记录：{act.activation_id}")
    out.append(f"单号：{ticket.ticket_id}    来客：{ticket.visitor.name}"
               f"（{ticket.visitor.visitor_id}·"
               f"{PROFILE_LABELS.get(ticket.visitor.profile, ticket.visitor.profile)}）")
    out.append(f"活动：{ticket.letter_id} / {ticket.event_number}"
               + (f"  {cert['event_title']}" if cert else ""))
    out.append(f"适用人群：{cert['audience_label'] if cert else ticket.visitor.audience}")
    out.append(f"路线依据版本：{doc.get('version')}")
    out.append(f"依据编号：{doc.get('basis_id')}")
    out.append(f"依据校验：{doc.get('checksum')}")
    map_ref = doc.get("map_identity", {}).get("letter_map_ref")
    if map_ref:
        out.append(f"实际地图：{map_ref.get('asset_id')} sha256={map_ref.get('sha256','')[:16]}…"
                   f" 变体={doc['map_identity'].get('map_variant')}")
    shift = None
    out.append(f"启用方式：{METHOD_CN.get(act.method, act.method)}")
    if act.walkthrough_id:
        out.append(f"现场复核走查单：{act.walkthrough_id}（值班长复核权限认证）")
    if act.resource_ids:
        out.append(f"当班助行设备/护送：{', '.join(act.resource_ids)}")
    out.append(f"签发时间：{issued_at}")
    if handover_at:
        out.append(f"入口交付时间：{handover_at}")
    out.append("-" * 70)

    if act.segments:
        out.append("分段通行（每到一个检查点，由控制台核验该段令牌后放行）：")
        for seg in act.segments:
            out.append(f"  段{seg.seq} {seg.segment_id} 令牌 {seg.token} "
                       f"状态 {seg.status}：{seg.label}")
            e = seg.edge
            out.append(_edge_line(seg.seq, {**e, "source": e.get("source", "")},
                                  labels))
        out.append("-" * 70)
        out.append("各段依次启用/签到；已确认封闭的段不会出现在本凭证中。")
    else:
        out.append("路线步骤：")
        for i, e in enumerate(act.route.get("edges", []), 1):
            out.append(_edge_line(i, e, labels))
        out.append("-" * 70)
        if act.route.get("has_stairs"):
            out.append("注意：本路线含楼梯（仅适用通用人群）。")
        else:
            out.append("本路线全程无阶，适合行动不便/轮椅来客。")

    out.append("")
    out.append("安全声明：本凭证由到场控制台消费上述版本化路线依据，叠加当前值班")
    out.append("封闭通知与当班资源后真实激活；随信旧纸仅留作事后核对，不构成放行")
    out.append("依据，活动安全决定不取决于来客何时拿到旧纸。")
    out.append("=" * 70)
    return "\n".join(out) + "\n"


def render_pass_html(ticket: Ticket, act: Activation, doc: dict,
                      *, issued_at: str) -> str:
    text = render_pass_text(ticket, act, doc, issued_at=issued_at)
    body = html.escape(text).replace("\n", "<br>")
    return (
        "<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
        f"<title>通行凭证 {html.escape(act.token)}</title>"
        "<style>body{font-family:ui-monospace,Menlo,monospace;max-width:860px;"
        "margin:2em auto;white-space:pre-wrap;line-height:1.5}"
        ".seal{border:3px solid #1a5;border-radius:8px;padding:1em}</style>"
        "</head><body><div class='seal'>"
        f"{body}</div></body></html>"
    )
