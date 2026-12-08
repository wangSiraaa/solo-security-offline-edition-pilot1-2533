"""Command-line reading-room: import, browse, print, school packs.

Subcommands
-----------
``import``   Seal a wire mailbox into a local edition, optionally fetching
             shared public illustrations from a running local supply station.
``browse``   Print the (offline) contents of a sealed letter.
``print``    Sign out and print entry guidance for a selected event.
``bases``    Show which delivered route bases can sign guidance for an event.
``ledger``   Write the verifiable source ledger of a sealed edition: which
             local material is real (hash-checked) and which is only a
             labelled substitute that can never be licensed.
``pack``     Build an importable school material pack from granted assets.
``admit``    A school's preparation program imports a pack under its own
             contract, target grade and installed courseware version.

No ``browse``/``print``/``bases`` invocation contacts the network.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import routing
from .edition import load_edition, seal_issue
from .licensing import (
    LicenseCatalog,
    build_school_pack,
    source_ledger,
)
from .reader import (
    ReaderError,
    available_bases,
    render_guidance_html,
    render_guidance_text,
    render_letter_html,
    render_letter_text,
)
from .school_pack import SchoolContract, SchoolProfile, import_pack
from .wire import load_mailbox


def _cmd_import(args) -> int:
    mailbox = load_mailbox(args.mailbox)
    edition = seal_issue(
        mailbox,
        args.edition,
        base_url=args.base_url,
        allow_network=bool(args.base_url),
    )
    summary = {
        "edition_id": edition.edition_id,
        "issue": edition.issue,
        "letters": [l.letter_id for l in edition.letters],
        "assets": len(edition.assets),
        "substitutions": edition.substitutions,
        "source": edition.source,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_browse(args) -> int:
    edition = load_edition(args.edition)
    letter = edition.letter(args.letter)
    if args.format == "html":
        out = render_letter_html(edition, letter, selected_event=args.event)
    else:
        out = render_letter_text(edition, letter, selected_event=args.event)
    _emit(out, args.output)
    return 0


def _cmd_print(args) -> int:
    edition = load_edition(args.edition)
    letter = edition.letter(args.letter)
    try:
        if args.format == "html":
            out = render_guidance_html(
                edition, letter, args.event, mode=args.mode, basis=args.basis
            )
        else:
            out = render_guidance_text(
                edition, letter, args.event, mode=args.mode, basis=args.basis
            )
    except (routing.RouteError, ReaderError, KeyError) as exc:
        print(f"无法签出指引：{exc}", file=sys.stderr)
        return 2
    _emit(out, args.output)
    return 0


def _cmd_bases(args) -> int:
    edition = load_edition(args.edition)
    letter = edition.letter(args.letter)
    for mode in routing.MODES:
        bases = available_bases(edition, letter, args.event, mode)
        print(f"{mode}: {', '.join(bases) or '（无可用依据）'}")
    return 0


def _cmd_ledger(args) -> int:
    edition = load_edition(args.edition)
    ledger = source_ledger(edition)
    out = Path(args.output) if args.output else Path(args.edition) / "source_ledger.json"
    out.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    usable = [a for a in ledger["assets"] if a["usable"]]
    blocked = [a for a in ledger["assets"] if not a["usable"]]
    print(json.dumps({
        "ledger": str(out),
        "real_local_assets": [a["asset_key"] for a in usable],
        "non_licensable": [
            {"asset_key": a["asset_key"], "reason": a["reason"]} for a in blocked
        ],
    }, ensure_ascii=False, indent=2))
    return 0


def _cmd_pack(args) -> int:
    edition = load_edition(args.edition)
    catalog = LicenseCatalog.load(args.catalog) if args.catalog else None
    grants = [catalog.get(gid) for gid in args.grants] if catalog else []
    if not grants:
        print("pack 需要 --catalog 与至少一个 --grant", file=sys.stderr)
        return 2
    manifest = build_school_pack(
        edition, grants, args.out,
        pack_id=args.pack_id,
        certified=args.certified,
        catalog=catalog,
    )
    print(json.dumps({
        "pack_id": manifest["pack_id"],
        "packed": [a["asset_id"] for a in manifest["assets"]],
        "excluded": manifest["excluded"],
        "certified_static": manifest["certified_static"],
        "out": args.out,
    }, ensure_ascii=False, indent=2))
    return 0


def _cmd_admit(args) -> int:
    contract = SchoolContract.create(
        args.school_id, args.school_name, set(args.grants)
    )
    profile = SchoolProfile(
        contract=contract,
        target_grade=args.grade,
        courseware_format=args.format,
    )
    catalog = LicenseCatalog.load(args.catalog) if args.catalog else None
    report = import_pack(
        args.pack, profile, args.out, catalog=catalog,
    )
    print(json.dumps({
        "school_id": report.school_id,
        "imported": report.imported_asset_ids(),
        "denied": report.denied,
        "expired_pack": report.expired_pack,
        "report": str(Path(args.out) / "import_report.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


def _emit(text: str, output: str | None) -> None:
    if output:
        Path(output).write_text(text, encoding="utf-8")
        print(f"写入 {output}")
    else:
        print(text)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="reading-room", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("import", help="封存一期刊物为本地版")
    pi.add_argument("--mailbox", required=True, help="wire 邮箱 JSON")
    pi.add_argument("--edition", required=True, help="本地版目录")
    pi.add_argument("--base-url", default=None,
                    help="本地供图站基址；省略则完全离线（公共图记为替代）")
    pi.set_defaults(func=_cmd_import)

    pb = sub.add_parser("browse", help="翻阅已封存信件（离线）")
    pb.add_argument("--edition", required=True)
    pb.add_argument("--letter", required=True)
    pb.add_argument("--event", default=None)
    pb.add_argument("--format", choices=["text", "html"], default="text")
    pb.add_argument("--output", default=None)
    pb.set_defaults(func=_cmd_browse)

    pp = sub.add_parser("print", help="签出入场指引（离线）")
    pp.add_argument("--edition", required=True)
    pp.add_argument("--letter", required=True)
    pp.add_argument("--event", required=True, help="活动号")
    pp.add_argument("--mode", choices=list(routing.MODES), default=routing.STANDARD)
    pp.add_argument("--basis", default="auto",
                    choices=["auto", routing.LETTER_MAP, routing.LETTER_TEXT,
                             routing.COMMON_MAP])
    pp.add_argument("--format", choices=["text", "html"], default="text")
    pp.add_argument("--output", default=None)
    pp.set_defaults(func=_cmd_print)

    pbs = sub.add_parser("bases", help="列出某活动可用的路线依据")
    pbs.add_argument("--edition", required=True)
    pbs.add_argument("--letter", required=True)
    pbs.add_argument("--event", required=True)
    pbs.set_defaults(func=_cmd_bases)

    pl = sub.add_parser("ledger", help="写出封刊素材的可核来源台账")
    pl.add_argument("--edition", required=True)
    pl.add_argument("--output", default=None, help="默认写到封刊目录 source_ledger.json")
    pl.set_defaults(func=_cmd_ledger)

    pp = sub.add_parser("pack", help="按授权构建外校可导入的素材包")
    pp.add_argument("--edition", required=True)
    pp.add_argument("--catalog", required=True, help="许可台账 JSON（撤销依据）")
    pp.add_argument("--grant", dest="grants", action="append", required=True,
                    help="纳入包内的授权 id，可重复")
    pp.add_argument("--pack-id", required=True)
    pp.add_argument("--out", required=True)
    pp.add_argument("--certified", action="store_true",
                    help="标记为当日有效的静态认证小课包")
    pp.set_defaults(func=_cmd_pack)

    pa = sub.add_parser("admit", help="备课程序按本校条件导入素材包")
    pa.add_argument("--pack", required=True)
    pa.add_argument("--school-id", required=True)
    pa.add_argument("--school-name", required=True)
    pa.add_argument("--grade", type=int, required=True, help="目标年级")
    pa.add_argument("--format", required=True, help="本机可装课件版本")
    pa.add_argument("--grant", dest="grants", action="append", required=True,
                    help="本校合同已签授权 id，可重复")
    pa.add_argument("--catalog", default=None,
                    help="联网教室可给当前许可台账；省略则只按包内快照")
    pa.add_argument("--out", required=True)
    pa.set_defaults(func=_cmd_admit)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
