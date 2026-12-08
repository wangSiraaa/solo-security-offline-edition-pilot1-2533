"""Sealed-side licensing and the embeddable school material pack.

The sealed edition (see :mod:`reading_room.edition`) keeps every picture
*exactly where it came from*: an inline picture is a real local file, a
fetched public illustration is a real local file, while a per-subscriber
picture or a picture that could not be fetched exists only as a clearly
labelled *substitute* placeholder.  Two pictures may be byte-identical and
still have different owners.

This module builds the export side of that story: the library may grant an
external school a *teaching* right over a picture it genuinely holds, and
pack that picture into a file a lesson-preparation program can import.  It
never invents a right over a picture it does not hold -- in particular, the
byte-identical "twin" that only exists as a subscriber substitute can never
be licensed, no matter that it looks the same as an inline picture that can.

Three pieces of evidence travel with every granted asset:

* **verifiable source** -- the sealed asset key, its provenance
  (``inline``/``public``), the original address if any, and the SHA-256 of
  the bytes actually sealed locally;
* **derivable use** -- the concrete teaching purposes the licence permits
  and the grades/courseware formats it may be embedded into;
* **revocation basis** -- the grant id, its issuing authority, its validity
  window and the licence catalog the grant lives in, so a later revocation
  or expiry can be checked against a durable record.

Only standard-library types are used, and every record is plain JSON, so an
external lesson-preparation program can read the pack without this package.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from .edition import Edition, load_edition

SCHOOL_PACK_FORMAT = "school-pack/1"

#: Purpose tag for embedding a picture into lesson courseware.
USE_LESSON_COURSEWARE = "lesson_courseware"
#: Purpose tag for projecting/printing the picture during a signed class.
USE_CLASSROOM_DISPLAY = "classroom_display"

KNOWN_USES = (USE_LESSON_COURSEWARE, USE_CLASSROOM_DISPLAY)


class LicensingError(RuntimeError):
    """Raised when a grant or a pack cannot be built or verified."""


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def _parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 stamp, treating a bare date as end-of-day UTC."""
    if not value:
        raise LicensingError("empty date stamp")
    text = value.strip()
    if len(text) == 10:  # YYYY-MM-DD -> the whole calendar day, UTC
        return datetime(int(text[0:4]), int(text[5:7]),
                        int(text[8:10]), 23, 59, 59, tzinfo=timezone.utc)
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _parse_iso_date(value: str) -> date:
    return _parse_iso(value).date()


# ---------------------------------------------------------------------------
# Grants and the licence catalog
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Grant:
    """One teaching licence over one sealed asset.

    ``asset_key`` is the sealed-edition composite key (``owner::asset_id``),
    never the picture's appearance: the inline promo and its
    byte-identical subscriber twin carry different keys, so a grant over one
    cannot cover the other.
    """

    grant_id: str
    asset_key: str
    licensee: str
    issued_by: str
    uses: tuple[str, ...]
    grades: tuple[int, ...]          # inclusive school-grade range
    courseware_formats: tuple[str, ...]
    issued_on: str                   # ISO date
    valid_until: str                 # ISO date; the grant holds through this day
    note: str = ""

    @property
    def grade_min(self) -> int:
        return min(self.grades)

    @property
    def grade_max(self) -> int:
        return max(self.grades)

    def permits_grade(self, grade: int) -> bool:
        return self.grade_min <= grade <= self.grade_max

    def permits_format(self, fmt: str) -> bool:
        return fmt in self.courseware_formats

    def valid_on(self, day: date) -> bool:
        return _parse_iso_date(self.issued_on) <= day <= _parse_iso_date(self.valid_until)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["uses"] = list(self.uses)
        data["grades"] = list(self.grades)
        data["courseware_formats"] = list(self.courseware_formats)
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> "Grant":
        try:
            return cls(
                grant_id=raw["grant_id"],
                asset_key=raw["asset_key"],
                licensee=raw["licensee"],
                issued_by=raw["issued_by"],
                uses=tuple(raw["uses"]),
                grades=tuple(int(g) for g in raw["grades"]),
                courseware_formats=tuple(raw["courseware_formats"]),
                issued_on=raw["issued_on"],
                valid_until=raw["valid_until"],
                note=raw.get("note", ""),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LicensingError(f"malformed grant record: {exc}") from exc


@dataclass
class Revocation:
    """The durable basis for withdrawing a previously issued grant."""

    grant_id: str
    revoked_on: str
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "Revocation":
        return cls(
            grant_id=raw["grant_id"],
            revoked_on=raw["revoked_on"],
            reason=raw.get("reason", ""),
        )


class LicenseCatalog:
    """Append-only registry of issued grants and their revocations.

    The catalog is the *revocation basis*: a pack snapshots the grants it was
    built with, but an import that can reach the catalog re-checks current
    status, so a revoked or expired grant stops further imports even against
    an old pack file.
    """

    def __init__(self, grants: list[Grant] | None = None,
                 revocations: list[Revocation] | None = None):
        self._grants: dict[str, Grant] = {}
        self._revocations: dict[str, Revocation] = {}
        for grant in grants or []:
            self.issue(grant)
        for rev in revocations or []:
            self.revoke(rev.grant_id, rev.revoked_on, rev.reason)

    # -- mutation ---------------------------------------------------------
    def issue(self, grant: Grant) -> Grant:
        if grant.grant_id in self._grants:
            raise LicensingError(f"grant id {grant.grant_id!r} already issued")
        if not grant.uses:
            raise LicensingError(f"grant {grant.grant_id!r} permits no use")
        unknown = [u for u in grant.uses if u not in KNOWN_USES]
        if unknown:
            raise LicensingError(f"grant {grant.grant_id!r} has unknown uses {unknown}")
        if not grant.grades:
            raise LicensingError(f"grant {grant.grant_id!r} names no grades")
        if not grant.courseware_formats:
            raise LicensingError(f"grant {grant.grant_id!r} names no courseware formats")
        if _parse_iso_date(grant.valid_until) < _parse_iso_date(grant.issued_on):
            raise LicensingError(f"grant {grant.grant_id!r} expires before issue")
        self._grants[grant.grant_id] = grant
        return grant

    def revoke(self, grant_id: str, revoked_on: str, reason: str) -> None:
        if grant_id not in self._grants:
            raise LicensingError(f"cannot revoke unknown grant {grant_id!r}")
        self._revocations[grant_id] = Revocation(grant_id, revoked_on, reason)

    # -- queries ----------------------------------------------------------
    def get(self, grant_id: str) -> Grant:
        try:
            return self._grants[grant_id]
        except KeyError:
            raise LicensingError(f"unknown grant {grant_id!r}") from None

    def grants_for(self, key: str) -> list[Grant]:
        return [g for g in self._grants.values() if g.asset_key == key]

    def is_revoked(self, grant_id: str) -> bool:
        return grant_id in self._revocations

    def revocation_of(self, grant_id: str) -> Revocation | None:
        return self._revocations.get(grant_id)

    def status_on(self, grant_id: str, day: date) -> str:
        """One of ``active`` / ``revoked`` / ``expired`` / ``unknown``."""
        if grant_id not in self._grants:
            return "unknown"
        rev = self._revocations.get(grant_id)
        if rev is not None and _parse_iso_date(rev.revoked_on) <= day:
            return "revoked"
        if not self._grants[grant_id].valid_on(day):
            return "expired"
        return "active"

    # -- persistence ------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "format": "licence-catalog/1",
            "grants": [g.to_dict() for g in self._grants.values()],
            "revocations": [r.to_dict() for r in self._revocations.values()],
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "LicenseCatalog":
        grants = [Grant.from_dict(g) for g in raw.get("grants", [])]
        revs = [Revocation.from_dict(r) for r in raw.get("revocations", [])]
        return cls(grants, revs)

    def write(self, path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, path) -> "LicenseCatalog":
        with open(path, "r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))


# ---------------------------------------------------------------------------
# Verifiable sources of the real local material
# ---------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_local_source(edition: Edition, key: str) -> dict:
    """Return a verifiable source record for a sealed asset.

    The record is only *usable* (``usable=True``) when the edition holds the
    real picture locally: the file exists and its SHA-256 matches the digest
    recorded at seal time, and the asset was not substituted.  A substitute
    (the per-subscriber twin, or a missing public picture) yields
    ``usable=False`` with the substitution reason attached, which is exactly
    what stops it being licensed or packed.
    """
    asset = edition.asset(key)
    local = edition.local_path(key)
    record = {
        "asset_key": asset.key,
        "asset_id": asset.asset_id,
        "owner": asset.owner,
        "provenance": asset.provenance,
        "original_url": asset.original_url,
        "sealed_sha256": asset.sha256,
        "local_file": asset.local_file,
        "exists": local.exists(),
        "sha256_matches": False,
        "usable": False,
        "reason": "",
    }
    if asset.substituted:
        record["reason"] = asset.note or "substituted illustration, no real bytes held"
        return record
    if not local.exists():
        record["reason"] = "sealed local file is missing"
        return record
    actual = _sha256_file(local)
    record["sha256_matches"] = actual == asset.sha256
    if not record["sha256_matches"]:
        record["reason"] = "local file hash differs from the sealed record"
        return record
    record["usable"] = True
    return record


def source_ledger(edition: Edition) -> dict:
    """Every sealed asset with its checked source, usable ones first.

    Written next to the sealed edition, this is the library's auditable
    answer to "which real local material could a grant ever rest on, and
    which look-alikes are only substitutes?".
    """
    records = [verify_local_source(edition, key) for key in sorted(edition.assets)]
    return {
        "format": "source-ledger/1",
        "edition_id": edition.edition_id,
        "issue": edition.issue,
        "generated_on": today_utc().isoformat(),
        "assets": records,
    }


def require_real_source(edition: Edition, key: str) -> dict:
    """Assert a grant rests on real, hash-verified local bytes."""
    record = verify_local_source(edition, key)
    if not record["usable"]:
        raise LicensingError(
            f"cannot license {key!r}: {record['reason'] or 'not a real local asset'}"
        )
    return record


# ---------------------------------------------------------------------------
# School material pack
# ---------------------------------------------------------------------------

@dataclass
class PackedAsset:
    """One pack entry: the grant, its verifiable source and the payload file."""

    grant_id: str
    asset_key: str
    asset_id: str
    owner: str
    provenance: str
    original_url: str
    sha256: str
    file: str
    uses: list[str]
    grades: list[int]
    courseware_formats: list[str]
    licensee: str
    issued_by: str
    issued_on: str
    valid_until: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "PackedAsset":
        return cls(**raw)


def _manifest_digest(manifest: dict) -> str:
    """Stable hash over everything in the manifest except its own digest."""
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def build_school_pack(
    edition: Edition,
    grants: list[Grant],
    out_dir,
    *,
    pack_id: str,
    certified: bool = False,
    catalog: LicenseCatalog | None = None,
    only_grant_ids: list[str] | None = None,
) -> dict:
    """Build a pack a lesson-preparation program can actually import.

    Every grant is checked against the sealed edition: it must rest on real,
    hash-verified local bytes (never a substitute), and its ``asset_key``
    must exist in this edition.  Assets that fail are *excluded with a
    recorded reason* rather than silently dropped, so the manifest shows why
    the subscriber look-alike cannot travel.

    ``certified=True`` marks a narrow, static "certified lesson pack" that a
    network-less classroom may keep until ``valid_until``.  When a catalog is
    supplied it is the live revocation basis; the pack also snapshots grant
    status at build time so an offline import still has something to check.
    """
    if not grants:
        raise LicensingError("a school pack needs at least one grant")
    wanted = set(only_grant_ids) if only_grant_ids is not None else None
    out = Path(out_dir)
    payload_dir = out / "assets"
    payload_dir.mkdir(parents=True, exist_ok=True)
    day = today_utc()

    packed: list[PackedAsset] = []
    excluded: list[dict] = []
    grant_snapshot: list[dict] = []

    for grant in grants:
        if wanted is not None and grant.grant_id not in wanted:
            continue
        if catalog is not None:
            if catalog.get(grant.grant_id) != grant:
                raise LicensingError(
                    f"grant {grant.grant_id!r} differs from the licence catalog record"
                )
        # Real, verifiable local source -- substitutes are refused here.
        try:
            source = require_real_source(edition, grant.asset_key)
        except LicensingError as exc:
            excluded.append({
                "grant_id": grant.grant_id,
                "asset_key": grant.asset_key,
                "reason": str(exc),
            })
            continue
        if not grant.valid_on(day):
            excluded.append({
                "grant_id": grant.grant_id,
                "asset_key": grant.asset_key,
                "reason": f"grant not in force on {day.isoformat()} "
                          f"(window {grant.issued_on}..{grant.valid_until})",
            })
            continue
        if catalog is not None and catalog.is_revoked(grant.grant_id):
            rev = catalog.revocation_of(grant.grant_id)
            excluded.append({
                "grant_id": grant.grant_id,
                "asset_key": grant.asset_key,
                "reason": f"revoked on {rev.revoked_on}: {rev.reason}",
            })
            continue

        asset = edition.asset(grant.asset_key)
        local = edition.local_path(asset.key)
        ext = Path(local).suffix or ".bin"
        payload_name = f"{asset.asset_id}{ext}"
        (payload_dir / payload_name).write_bytes(local.read_bytes())

        packed.append(PackedAsset(
            grant_id=grant.grant_id,
            asset_key=asset.key,
            asset_id=asset.asset_id,
            owner=asset.owner,
            provenance=asset.provenance,
            original_url=asset.original_url,
            sha256=asset.sha256,
            file=f"assets/{payload_name}",
            uses=list(grant.uses),
            grades=[grant.grade_min, grant.grade_max],
            courseware_formats=list(grant.courseware_formats),
            licensee=grant.licensee,
            issued_by=grant.issued_by,
            issued_on=grant.issued_on,
            valid_until=grant.valid_until,
        ))
        status = catalog.status_on(grant.grant_id, day) if catalog else "active"
        grant_snapshot.append({
            "grant_id": grant.grant_id,
            "status_at_build": status,
            "revocation": (
                catalog.revocation_of(grant.grant_id).to_dict()
                if catalog is not None and catalog.is_revoked(grant.grant_id)
                else None
            ),
        })

    if not packed:
        raise LicensingError("no grant could be packed; see exclusions: "
                             + json.dumps(excluded, ensure_ascii=False))

    manifest = {
        "format": SCHOOL_PACK_FORMAT,
        "pack_id": pack_id,
        "edition_id": edition.edition_id,
        "issue": edition.issue,
        "built_on": day.isoformat(),
        "certified_static": certified,
        "catalog_basis": (
            "licence-catalog/1" if catalog is not None
            else "grant-snapshot-only"
        ),
        "grant_status_at_build": grant_snapshot,
        "assets": [p.to_dict() for p in packed],
        "excluded": excluded,
    }
    manifest["manifest_sha256"] = _manifest_digest(manifest)
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if catalog is not None:
        catalog.write(out / "grants_catalog.json")
    return manifest


def load_pack(pack_dir) -> dict:
    path = Path(pack_dir) / "manifest.json"
    with open(path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    if manifest.get("format") != SCHOOL_PACK_FORMAT:
        raise LicensingError(
            f"unsupported school-pack format {manifest.get('format')!r}"
        )
    digest = manifest.get("manifest_sha256", "")
    if digest != _manifest_digest(manifest):
        raise LicensingError("manifest digest mismatch; pack may be tampered with")
    return manifest


def verify_pack_payload(pack_dir, manifest: dict | None = None) -> None:
    """Hash-check every payload file against the manifest."""
    pack_dir = Path(pack_dir)
    manifest = manifest or load_pack(pack_dir)
    for entry in manifest["assets"]:
        data = (pack_dir / entry["file"]).read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != entry["sha256"]:
            raise LicensingError(
                f"payload {entry['file']!r} hash differs from the manifest"
            )
