"""Baseline check: the school pack licenses the real twin, never the substitute.

Runs the full sealed-side -> pack -> school-import story in a throwaway
directory and asserts the headline rules without the unittest harness:

* the inline promo is a real licensable source; its byte-identical
  per-subscriber twin stays a non-licensable substitute;
* a normal new school imports the granted picture with provenance;
* revoking only the licence (same school, same pack) changes the result;
* a school authorised for other grades cannot reuse the same pack.
"""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from reading_room import school_fixtures as sf
from reading_room.edition import seal_issue
from reading_room.fixtures import write_fixtures, write_station
from reading_room.licensing import build_school_pack, verify_local_source
from reading_room.school_pack import import_pack
from reading_room.supply import SupplyStation
from reading_room.wire import load_mailbox

DAY = date(2026, 12, 8)

with TemporaryDirectory() as directory:
    root = Path(directory)
    write_fixtures(root / "inputs")
    station = root / "images"
    write_station(station)
    with SupplyStation(station, root / "requests.log") as server:
        edition = seal_issue(
            load_mailbox(root / "inputs" / "issue.json"),
            root / "edition",
            base_url=server.base_url,
        )

    real = verify_local_source(edition, sf.KEY_INLINE_PROMO)
    twin = verify_local_source(edition, sf.KEY_TWIN_SUBSTITUTE)
    assert real["usable"] and not twin["usable"]

    catalog = sf.build_catalog()
    manifest = build_school_pack(
        edition, sf.grants_for_full_pack(), root / "pack",
        pack_id="baseline-pack", catalog=catalog,
    )
    packed_keys = {a["asset_key"] for a in manifest["assets"]}
    assert sf.KEY_INLINE_PROMO in packed_keys
    assert sf.KEY_TWIN_SUBSTITUTE not in packed_keys

    yihe = sf.profile(sf.school_yihe_contract("G-1001", "G-1002"), 8, sf.FMT_MODERN)
    ok = import_pack(root / "pack", yihe, root / "in_ok", catalog=catalog, day=DAY)
    assert "promo_a" in ok.imported_asset_ids()

    catalog.revoke("G-1001", DAY.isoformat(), "baseline revocation")
    after = import_pack(root / "pack", yihe, root / "in_revoked",
                        catalog=catalog, day=DAY)
    assert "promo_a" not in after.imported_asset_ids()

    beilin = sf.profile(sf.school_beilin_contract("G-2001"), 8, sf.FMT_MODERN)
    blocked = import_pack(root / "pack", beilin, root / "in_beilin",
                          catalog=sf.build_catalog(), day=DAY)
    assert blocked.imported == []
print("The embeddable pack carries only the real, granted picture; "
      "the look-alike substitute, revocation and cross-grade reuse are refused.")
