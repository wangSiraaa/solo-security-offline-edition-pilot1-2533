"""School-side import of an embeddable material pack.

This is the lesson-preparation side.  It is deliberately given *only* what a
real preparation program would hold:

* the school's own **contract** (which licences/grants the school signed),
* the **target grade** of the lesson being prepared, and
* the **courseware format/version** the classroom machines can actually open;

plus the pack directory the library exported.  It never sees the sealed
edition, the supply station or the mailbox, so it cannot "borrow" a picture
from another context -- it can only take bytes that physically travelled in
the pack, and only when all three independent conditions hold.

The three conditions are evaluated independently and each produces its own
denial reason:

1. **contract** -- the pack entry's grant must be one this school signed;
2. **grade** -- the grant's grade window must contain the lesson grade;
3. **courseware version** -- the grant must name the format the school's
   installed courseware can load.

Two further time/authority checks apply regardless: a *certified static*
pack is only usable through its certification day, and (when the current
licence catalog is reachable) a revoked or expired grant is refused even
though the old pack still contains the bytes.  Every accepted import is
written with a provenance record, so later use is traceable back to the
grant and the sealed asset.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .licensing import (
    _parse_iso_date,
    load_pack,
    today_utc,
    verify_pack_payload,
)


@dataclass(frozen=True)
class SchoolContract:
    """The grants one school actually signed, identified by grant id."""

    school_id: str
    school_name: str
    signed_grant_ids: frozenset[str]

    @classmethod
    def create(cls, school_id: str, school_name: str, grant_ids) -> "SchoolContract":
        return cls(school_id, school_name, frozenset(grant_ids))


@dataclass(frozen=True)
class SchoolProfile:
    """What the preparation program knows about its own school and classroom."""

    contract: SchoolContract
    target_grade: int
    courseware_format: str  # e.g. "pptx-v2024" -- the format installed locally

    @property
    def school_id(self) -> str:
        return self.contract.school_id


@dataclass
class ImportedAsset:
    """One successful import: the local copy plus where it came from."""

    grant_id: str
    asset_key: str
    asset_id: str
    local_file: str
    sha256: str
    provenance: dict


@dataclass
class ImportReport:
    school_id: str
    pack_id: str
    target_grade: int
    courseware_format: str
    imported: list[ImportedAsset] = field(default_factory=list)
    denied: list[dict] = field(default_factory=list)
    expired_pack: bool = False

    @property
    def ok(self) -> bool:
        return bool(self.imported) and not self.expired_pack

    def imported_asset_ids(self) -> list[str]:
        return [a.asset_id for a in self.imported]


def _deny(report: ImportReport, entry: dict, reason: str, code: str) -> None:
    report.denied.append({
        "grant_id": entry["grant_id"],
        "asset_key": entry["asset_key"],
        "asset_id": entry["asset_id"],
        "code": code,
        "reason": reason,
    })


def evaluate_entry(
    entry: dict,
    profile: SchoolProfile,
    *,
    day: date,
) -> str | None:
    """Check the three independent conditions; return a denial code or None.

    The checks are deliberately separate so a caller can see *which*
    condition failed instead of getting one opaque refusal.
    """
    # 1) contract: the school must actually hold this grant.
    if entry["grant_id"] not in profile.contract.signed_grant_ids:
        return "contract_not_signed"
    # 2) grade: the lesson grade must fall inside the granted window.
    grade_min, grade_max = entry["grades"]
    if not (grade_min <= profile.target_grade <= grade_max):
        return "grade_outside_grant"
    # 3) courseware version: the installed format must be one of the granted ones.
    if profile.courseware_format not in entry["courseware_formats"]:
        return "courseware_format_unsupported"
    # Validity window still applies on top of the three conditions.
    if not (_parse_iso_date(entry["issued_on"]) <= day
            <= _parse_iso_date(entry["valid_until"])):
        return "grant_not_in_force"
    return None


_DENIAL_TEXT = {
    "contract_not_signed": "本校合同未包含该素材授权",
    "grade_outside_grant": "目标年级不在授权年级范围内",
    "courseware_format_unsupported": "本机课件版本不在授权可装格式内",
    "grant_not_in_force": "授权不在有效期内",
    "grant_revoked": "授权已被许可人撤销",
    "grant_expired_in_catalog": "授权在许可台账中已过期",
}


def import_pack(
    pack_dir,
    profile: SchoolProfile,
    import_root,
    *,
    catalog=None,
    day: date | None = None,
) -> ImportReport:
    """Import every pack entry the school is genuinely permitted to use.

    ``catalog`` is optional: a network-less classroom works from the pack's
    own grant snapshot, while a connected preparation room passes the current
    :class:`~reading_room.licensing.LicenseCatalog` so revocations take
    effect immediately.
    """
    pack_dir = Path(pack_dir)
    day = day or today_utc()
    manifest = load_pack(pack_dir)
    verify_pack_payload(pack_dir, manifest)

    report = ImportReport(
        school_id=profile.school_id,
        pack_id=manifest["pack_id"],
        target_grade=profile.target_grade,
        courseware_format=profile.courseware_format,
    )

    # A certified static pack is a narrow snapshot kept for a specific day;
    # after that day the snapshot itself is stale and nothing may be taken.
    if manifest.get("certified_static"):
        certified_day = _parse_iso_date(manifest["built_on"])
        if day > certified_day:
            report.expired_pack = True
            for entry in manifest["assets"]:
                _deny(report, entry,
                      f"静态认证课包已于 {certified_day.isoformat()} 到期，"
                      "需在联网教室按当前目录重新领件",
                      "certified_pack_expired")
            _write_report(import_root, manifest, report)
            return report

    out = Path(import_root)
    files_dir = out / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    for entry in manifest["assets"]:
        code = evaluate_entry(entry, profile, day=day)

        # Live authority check overrides the pack's build-time snapshot.
        if code is None and catalog is not None:
            status = catalog.status_on(entry["grant_id"], day)
            if status == "unknown":
                code = "contract_not_signed"
            elif status == "revoked":
                code = "grant_revoked"
            elif status == "expired":
                code = "grant_expired_in_catalog"

        if code is not None:
            reason = _DENIAL_TEXT[code]
            if code == "grant_revoked" and catalog is not None:
                rev = catalog.revocation_of(entry["grant_id"])
                if rev is not None:
                    reason = f"{reason}（{rev.revoked_on}：{rev.reason}）"
            _deny(report, entry, reason, code)
            continue

        src = pack_dir / entry["file"]
        dst = files_dir / Path(entry["file"]).name
        shutil.copyfile(src, dst)

        provenance = {
            "school_id": profile.school_id,
            "school_name": profile.contract.school_name,
            "pack_id": manifest["pack_id"],
            "edition_id": manifest["edition_id"],
            "grant_id": entry["grant_id"],
            "asset_key": entry["asset_key"],
            "asset_id": entry["asset_id"],
            "owner": entry["owner"],
            "provenance": entry["provenance"],
            "original_url": entry["original_url"],
            "sha256": entry["sha256"],
            "uses": entry["uses"],
            "grades": entry["grades"],
            "courseware_formats": entry["courseware_formats"],
            "issued_by": entry["issued_by"],
            "valid_until": entry["valid_until"],
            "imported_on": day.isoformat(),
            "source_pack": str(pack_dir.resolve()),
        }
        report.imported.append(ImportedAsset(
            grant_id=entry["grant_id"],
            asset_key=entry["asset_key"],
            asset_id=entry["asset_id"],
            local_file=str(dst.relative_to(out)),
            sha256=entry["sha256"],
            provenance=provenance,
        ))

    _write_report(out, manifest, report)
    return report


def _write_report(import_root, manifest: dict, report: ImportReport) -> None:
    out = Path(import_root)
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "school-import/1",
        "school_id": report.school_id,
        "pack_id": report.pack_id,
        "pack_format": manifest.get("format", "school-pack/1"),
        "certified_static": manifest.get("certified_static", False),
        "target_grade": report.target_grade,
        "courseware_format": report.courseware_format,
        "expired_pack": report.expired_pack,
        "imported": [
            {
                "grant_id": a.grant_id,
                "asset_key": a.asset_key,
                "asset_id": a.asset_id,
                "local_file": a.local_file,
                "sha256": a.sha256,
                "provenance": a.provenance,
            }
            for a in report.imported
        ],
        "denied": report.denied,
    }
    (out / "import_report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
