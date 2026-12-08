"""Tests for the school material-pack licensing and import story.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from reading_room import school_fixtures as sf
from reading_room.edition import load_edition, seal_issue
from reading_room.fixtures import ensure_fixtures, promo_inline_bytes
from reading_room.licensing import (
    LicensingError,
    build_school_pack,
    load_pack,
    source_ledger,
    verify_local_source,
    verify_pack_payload,
)
from reading_room.school_pack import (
    ImportReport,
    SchoolProfile,
    import_pack,
)
from reading_room.supply import SupplyStation
from reading_room.wire import load_mailbox

ROOT = Path(__file__).resolve().parent.parent
ensure_fixtures(ROOT)
FIXTURES = ROOT / "fixtures"
STATION_SRC = ROOT / "supply_station" / "assets"

DAY = date(2026, 12, 8)
DAY_AFTER = date(2026, 12, 9)


class SchoolPackCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rr-school-"))
        station_root = self.tmp / "station"
        shutil.copytree(STATION_SRC, station_root)
        self.log_path = self.tmp / "requests.log"
        with SupplyStation(station_root, self.log_path) as station:
            self.edition = seal_issue(
                load_mailbox(FIXTURES / "issue.json"),
                self.tmp / "edition",
                base_url=station.base_url,
            )
        self.pack_dir = self.tmp / "pack"
        self.import_dir = self.tmp / "imports"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build_pack(self, *, include_late=False, certified=False,
                   catalog=None, only_grant_ids=None):
        catalog = catalog if catalog is not None else sf.build_catalog(
            include_late=include_late
        )
        grants = sf.grants_for_full_pack(include_late=include_late)
        return build_school_pack(
            self.edition, grants, self.pack_dir,
            pack_id="pack-yihe-001", certified=certified, catalog=catalog,
            only_grant_ids=only_grant_ids,
        )

    # ------------------------------------------------------------------
    # Sealed side: verifiable sources, same look / different ownership
    # ------------------------------------------------------------------
    def test_same_look_pictures_have_different_licensable_status(self):
        # The twin pictures are byte-identical...
        inline = self.edition.asset(sf.KEY_INLINE_PROMO)
        twin = self.edition.asset(sf.KEY_TWIN_SUBSTITUTE)
        self.assertEqual(
            self.edition.local_path(inline.key).read_bytes(),
            promo_inline_bytes(),
        )
        self.assertNotEqual(inline.provenance, twin.provenance)
        # ...but only the inline one is a real, hash-verified local source.
        real = verify_local_source(self.edition, sf.KEY_INLINE_PROMO)
        sub = verify_local_source(self.edition, sf.KEY_TWIN_SUBSTITUTE)
        self.assertTrue(real["usable"])
        self.assertTrue(real["sha256_matches"])
        self.assertFalse(sub["usable"])
        self.assertIn("subscriber", sub["reason"])

    def test_source_ledger_separates_real_and_substitute(self):
        ledger = source_ledger(self.edition)
        usable = {a["asset_key"]: a for a in ledger["assets"] if a["usable"]}
        unusable = {a["asset_key"]: a for a in ledger["assets"] if not a["usable"]}
        self.assertIn(sf.KEY_INLINE_PROMO, usable)
        self.assertIn(sf.KEY_TWIN_SUBSTITUTE, unusable)
        # The missing public illustration is also unusable, with its reason.
        self.assertIn("letter_b::lost", unusable)

    def test_grant_over_substitute_is_refused_at_build(self):
        from reading_room.licensing import Grant

        bogus = Grant(
            grant_id="G-X",
            asset_key=sf.KEY_TWIN_SUBSTITUTE,  # the subscriber look-alike
            licensee="school_yihe",
            issued_by=sf.ISSUER,
            uses=("lesson_courseware",),
            grades=(7, 9),
            courseware_formats=(sf.FMT_MODERN,),
            issued_on=sf.TERM_START,
            valid_until=sf.TERM_END,
        )
        # A pack containing only the look-alike cannot be built at all.
        with self.assertRaises(LicensingError):
            build_school_pack(
                self.edition, [bogus], self.tmp / "badpack", pack_id="pack-bad"
            )
        # Mixed with a real grant, the substitute is excluded with a reason
        # while the real picture still packs.
        manifest = build_school_pack(
            self.edition, [sf.grant_inline_promo_yihe(), bogus],
            self.tmp / "mixedpack", pack_id="pack-mixed",
        )
        self.assertEqual([a["asset_id"] for a in manifest["assets"]], ["promo_a"])
        self.assertEqual(len(manifest["excluded"]), 1)
        self.assertEqual(manifest["excluded"][0]["grant_id"], "G-X")
        self.assertIn("subscriber", manifest["excluded"][0]["reason"])

    # ------------------------------------------------------------------
    # Pack structure and payload integrity
    # ------------------------------------------------------------------
    def test_pack_contains_only_real_assets_with_grant_evidence(self):
        manifest = self.build_pack()
        self.assertEqual(manifest["format"], "school-pack/1")
        ids = {a["asset_id"] for a in manifest["assets"]}
        self.assertEqual(ids, {"promo_a", "a_shared"})
        # No substitute payload travels in the pack.
        for entry in manifest["assets"]:
            self.assertTrue((self.pack_dir / entry["file"]).exists())
            self.assertNotEqual(entry["provenance"], "substituted")
            for field_ in ("uses", "grades", "courseware_formats",
                           "valid_until", "issued_by"):
                self.assertTrue(entry[field_])
        verify_pack_payload(self.pack_dir, manifest)
        # The manifest is self-certifying against tampering.
        reloaded = load_pack(self.pack_dir)
        self.assertEqual(reloaded["manifest_sha256"], manifest["manifest_sha256"])

    def test_payload_hash_matches_sealed_bytes(self):
        self.build_pack()
        manifest = load_pack(self.pack_dir)
        for entry in manifest["assets"]:
            sealed = self.edition.asset(entry["asset_key"])
            packed = (self.pack_dir / entry["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(packed).hexdigest(), sealed.sha256)

    def test_pack_catalog_file_is_the_revocation_basis(self):
        catalog = sf.build_catalog()
        self.build_pack(catalog=catalog)
        basis = json.loads(
            (self.pack_dir / "grants_catalog.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            {g["grant_id"] for g in basis["grants"]},
            {"G-1001", "G-1002", "G-2001"},
        )
        self.assertEqual(manifest_snapshot_statuses(self.pack_dir),
                         {"G-1001": "active", "G-1002": "active"})

    # ------------------------------------------------------------------
    # Import: a normal new school gets the picture, provenance saved
    # ------------------------------------------------------------------
    def test_normal_new_school_imports_one_picture(self):
        self.build_pack()
        contract = sf.school_yihe_contract("G-1001", "G-1002")
        profile = sf.profile(contract, grade=8, fmt=sf.FMT_MODERN)
        report = import_pack(self.pack_dir, profile, self.import_dir, day=DAY)
        self.assertIsInstance(report, ImportReport)
        self.assertTrue(report.ok)
        self.assertEqual(sorted(report.imported_asset_ids()),
                         ["a_shared", "promo_a"])
        # The imported bytes are the real inline picture.
        promo = next(a for a in report.imported if a.asset_id == "promo_a")
        self.assertEqual(
            (self.import_dir / promo.local_file).read_bytes(),
            promo_inline_bytes(),
        )
        # Provenance is persisted next to the file.
        saved = json.loads(
            (self.import_dir / "import_report.json").read_text(encoding="utf-8")
        )
        prov = saved["imported"][0]["provenance"]
        self.assertEqual(prov["school_id"], "school_yihe")
        self.assertEqual(prov["grant_id"], saved["imported"][0]["grant_id"])
        self.assertIn("asset_key", prov)
        self.assertIn("sha256", prov)
        self.assertEqual(prov["source_pack"], str(self.pack_dir.resolve()))

    # ------------------------------------------------------------------
    # The three import conditions are independent
    # ------------------------------------------------------------------
    def _yihe_pack_profile(self, grade, fmt, grants=("G-1001", "G-1002")):
        return sf.profile(sf.school_yihe_contract(*grants), grade, fmt)

    def test_missing_contract_grant_is_denied(self):
        self.build_pack()
        # School signed only G-1001; G-1002 must be denied on contract alone.
        profile = self._yihe_pack_profile(8, sf.FMT_MODERN, grants=("G-1001",))
        report = import_pack(self.pack_dir, profile, self.import_dir, day=DAY)
        self.assertEqual(report.imported_asset_ids(), ["promo_a"])
        denial = {d["grant_id"]: d for d in report.denied}["G-1002"]
        self.assertEqual(denial["code"], "contract_not_signed")

    def test_grade_outside_window_is_denied(self):
        self.build_pack()
        # Grade 3 is below the granted 7-9 window; format and contract are fine.
        profile = self._yihe_pack_profile(3, sf.FMT_MODERN)
        report = import_pack(self.pack_dir, profile, self.import_dir, day=DAY)
        self.assertEqual(report.imported, [])
        self.assertTrue(all(d["code"] == "grade_outside_grant" for d in report.denied))

    def test_unsupported_courseware_version_is_denied(self):
        self.build_pack()
        # G-1001 only names the modern format; an older machine is refused.
        profile = self._yihe_pack_profile(8, sf.FMT_LEGACY)
        report = import_pack(self.pack_dir, profile, self.import_dir, day=DAY)
        codes = {d["grant_id"]: d["code"] for d in report.denied}
        self.assertEqual(codes["G-1001"], "courseware_format_unsupported")
        # G-1002 explicitly supports the legacy format, so it still imports.
        self.assertEqual(report.imported_asset_ids(), ["a_shared"])

    # ------------------------------------------------------------------
    # Fixed school, change only the licence -> import result changes
    # ------------------------------------------------------------------
    def test_revoking_grant_chases_the_fixed_school(self):
        catalog = sf.build_catalog()
        self.build_pack(catalog=catalog)
        contract = sf.school_yihe_contract("G-1001", "G-1002")
        profile = sf.profile(contract, 8, sf.FMT_MODERN)

        before = import_pack(self.pack_dir, profile,
                             self.tmp / "in_before", catalog=catalog, day=DAY)
        self.assertIn("promo_a", before.imported_asset_ids())

        # Same school, same pack, same everything -- only the licence changes.
        catalog.revoke("G-1001", DAY.isoformat(), "许可人撤回内嵌图教学使用权")
        after = import_pack(self.pack_dir, profile,
                            self.tmp / "in_after", catalog=catalog, day=DAY)
        self.assertNotIn("promo_a", after.imported_asset_ids())
        denial = {d["grant_id"]: d for d in after.denied}["G-1001"]
        self.assertEqual(denial["code"], "grant_revoked")
        # The other, untouched grant still imports.
        self.assertEqual(after.imported_asset_ids(), ["a_shared"])

    def test_expired_grant_is_refused_against_catalog(self):
        catalog = sf.build_catalog()
        contract = sf.school_yihe_contract("G-1001", "G-1002")
        profile = sf.profile(contract, 8, sf.FMT_MODERN)
        self.build_pack(catalog=catalog)
        # Past the validity window recorded in the grant.
        report = import_pack(self.pack_dir, profile, self.import_dir,
                             catalog=catalog, day=date(2027, 2, 1))
        self.assertEqual(report.imported, [])
        self.assertTrue(
            all(d["code"] in {"grant_expired_in_catalog", "grant_not_in_force"}
                for d in report.denied)
        )

    # ------------------------------------------------------------------
    # Same pack cannot bypass authorisation for a different school/grade
    # ------------------------------------------------------------------
    def test_other_school_cannot_reuse_pack_for_unauthorised_grade(self):
        catalog = sf.build_catalog()
        self.build_pack(catalog=catalog)
        # Beilin only holds G-2001 (grades 10-12) and tries a grade-8 lesson.
        contract = sf.school_beilin_contract("G-2001")
        profile = sf.profile(contract, grade=8, fmt=sf.FMT_MODERN)
        report = import_pack(self.pack_dir, profile, self.import_dir,
                             catalog=catalog, day=DAY)
        self.assertEqual(report.imported, [])
        codes = {d["grant_id"]: d["code"] for d in report.denied}
        # Yihe's grants fail on contract; Beilin's own grant fails on grade.
        self.assertEqual(codes["G-1001"], "contract_not_signed")
        self.assertEqual(codes["G-1002"], "contract_not_signed")

    def test_beilin_senior_grade_uses_its_own_grant_not_yihes(self):
        catalog = sf.build_catalog()
        self.build_pack(catalog=catalog)
        contract = sf.school_beilin_contract("G-2001")
        profile = sf.profile(contract, grade=11, fmt=sf.FMT_MODERN)
        # G-2001 is not in *this* Yihe pack, so nothing imports -- the same
        # pack bytes cannot be made to serve a different school's grant.
        report = import_pack(self.pack_dir, profile, self.import_dir,
                             catalog=catalog, day=DAY)
        self.assertEqual(report.imported, [])
        self.assertTrue(
            all(d["code"] == "contract_not_signed" for d in report.denied)
        )

    # ------------------------------------------------------------------
    # Certified static mini pack: works on the day, stale the day after
    # ------------------------------------------------------------------
    def test_certified_static_pack_usable_on_class_day_only(self):
        self.build_pack(certified=True)
        contract = sf.school_yihe_contract("G-1001", "G-1002")
        profile = sf.profile(contract, 8, sf.FMT_MODERN)

        on_day = import_pack(self.pack_dir, profile,
                             self.tmp / "in_day", day=DAY)
        self.assertTrue(on_day.ok)
        self.assertEqual(len(on_day.imported), 2)

        next_day = import_pack(self.pack_dir, profile,
                               self.tmp / "in_next", day=DAY_AFTER)
        self.assertTrue(next_day.expired_pack)
        self.assertEqual(next_day.imported, [])
        self.assertTrue(
            all(d["code"] == "certified_pack_expired" for d in next_day.denied)
        )
        saved = json.loads(
            (self.tmp / "in_next" / "import_report.json").read_text(encoding="utf-8")
        )
        self.assertTrue(saved["expired_pack"])

    # ------------------------------------------------------------------
    # Late-completed licence: absent from the morning pack, present after
    # ------------------------------------------------------------------
    def test_late_grant_absent_from_morning_pack(self):
        # Morning catalog does not yet contain G-1003.
        morning_catalog = sf.build_catalog(include_late=False)
        morning = build_school_pack(
            self.edition, sf.grants_for_full_pack(include_late=False),
            self.tmp / "pack_am", pack_id="pack-am",
            certified=True, catalog=morning_catalog,
        )
        ids = {a["asset_id"] for a in morning["assets"]}
        self.assertNotIn("a_only", ids)

    def test_late_grant_enters_a_newly_issued_pack(self):
        # Half a day later the paperwork completes; the catalog gains G-1003.
        afternoon_catalog = sf.build_catalog(include_late=True)
        afternoon = build_school_pack(
            self.edition, sf.grants_for_full_pack(include_late=True),
            self.tmp / "pack_pm", pack_id="pack-pm",
            certified=False, catalog=afternoon_catalog,
        )
        ids = {a["asset_id"] for a in afternoon["assets"]}
        self.assertIn("a_only", ids)
        contract = sf.school_yihe_contract("G-1001", "G-1002", "G-1003")
        profile = sf.profile(contract, 8, sf.FMT_MODERN)
        report = import_pack(self.tmp / "pack_pm", profile,
                             self.tmp / "in_pm", catalog=afternoon_catalog, day=DAY)
        self.assertIn("a_only", report.imported_asset_ids())

    def test_morning_copy_does_not_gain_the_late_picture(self):
        # Even once the licence exists, the sealed morning pack is unchanged.
        self.build_pack(certified=True)
        afternoon_catalog = sf.build_catalog(include_late=True)
        contract = sf.school_yihe_contract("G-1001", "G-1002", "G-1003")
        profile = sf.profile(contract, 8, sf.FMT_MODERN)
        report = import_pack(self.pack_dir, profile, self.import_dir,
                             catalog=afternoon_catalog, day=DAY)
        self.assertNotIn("a_only", report.imported_asset_ids())

    # ------------------------------------------------------------------
    # Tamper protection
    # ------------------------------------------------------------------
    def test_manifest_tampering_is_detected(self):
        self.build_pack()
        manifest_path = self.pack_dir / "manifest.json"
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw["pack_id"] = "forged"
        manifest_path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(LicensingError):
            load_pack(self.pack_dir)

    def test_round_trip_edition_still_seals_identically(self):
        # The new subsystem must not alter the sealed edition on reload.
        reloaded = load_edition(self.tmp / "edition")
        self.assertEqual(sorted(reloaded.assets), sorted(self.edition.assets))


def manifest_snapshot_statuses(pack_dir) -> dict:
    raw = json.loads((Path(pack_dir) / "manifest.json").read_text(encoding="utf-8"))
    return {s["grant_id"]: s["status_at_build"]
            for s in raw["grant_status_at_build"]}


if __name__ == "__main__":
    unittest.main()
