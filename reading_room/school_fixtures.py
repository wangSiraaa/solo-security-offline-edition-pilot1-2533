"""Deterministic licensing fixtures for the school-pack story.

These sit on top of the sealed edition produced by
:mod:`reading_room.fixtures` and reuse its key fact: ``letter_a`` carries an
**inline** promo while ``letter_b`` references a byte-identical promo through
a per-subscriber address that is never fetched.  After sealing, the first is
a real local picture (licensable) and the second is only a labelled
substitute (never licensable), even though the two look exactly the same.

The cast:

* ``school_yihe`` （伊和中学） -- a normal new applicant, junior-high grades
  7-9, modern courseware;
* ``school_beilin`` （北林附中） -- a different school whose authorisation only
  covers senior-high grades 10-12, so it must not be able to reuse the same
  pack for a junior-high lesson;
* a catalogue of grants over *real* sealed assets, including one grant whose
  licence is only completed half a day later, used to demonstrate the
  late-approval and expired-copy rules.

All dates are fixed strings so the scenario is reproducible; the importer
takes an explicit ``day`` and never depends on the wall clock in tests.
"""

from __future__ import annotations

from .edition import asset_key
from .licensing import Grant, LicenseCatalog
from .school_pack import SchoolContract, SchoolProfile

# Fixed scenario clock (a normal teaching week).
DAY_LABEL = "2026-12-08"          # the signed class, pack certified for this day
DAY_LATE = "2026-12-08"           # late grant completed the same afternoon
DAY_AFTER = "2026-12-09"          # any later day: the certified static pack is stale
TERM_END = "2027-01-31"
TERM_START = "2026-09-01"

ISSUER = "馆方授权处"

# Courseware versions the two schools' preparation programs can install.
FMT_MODERN = "pptx-v2024"
FMT_LEGACY = "pptx-v2018"

# Sealed-asset keys (owner::asset_id) the grants rest on.
KEY_INLINE_PROMO = asset_key("letter_a", "promo_a")       # real inline bytes
KEY_TWIN_SUBSTITUTE = asset_key("letter_b", "promo_b")    # subscriber substitute
KEY_SHARED = asset_key("letter_a", "a_shared")            # real public picture
KEY_A_ONLY = asset_key("letter_a", "a_only")              # real public picture


# ---------------------------------------------------------------------------
# Schools
# ---------------------------------------------------------------------------

def school_yihe_contract(*grant_ids: str) -> SchoolContract:
    """The normal new school's contract: exactly the grants it signed."""
    return SchoolContract.create("school_yihe", "伊和中学", set(grant_ids))


def school_beilin_contract(*grant_ids: str) -> SchoolContract:
    return SchoolContract.create("school_beilin", "北林附中", set(grant_ids))


def profile(contract: SchoolContract, grade: int, fmt: str) -> SchoolProfile:
    return SchoolProfile(contract=contract, target_grade=grade, courseware_format=fmt)


# ---------------------------------------------------------------------------
# Grants
# ---------------------------------------------------------------------------

def grant_inline_promo_yihe() -> Grant:
    """Teaching right over the inline promo, junior-high, modern format."""
    return Grant(
        grant_id="G-1001",
        asset_key=KEY_INLINE_PROMO,
        licensee="school_yihe",
        issued_by=ISSUER,
        uses=("lesson_courseware", "classroom_display"),
        grades=(7, 9),
        courseware_formats=(FMT_MODERN,),
        issued_on=TERM_START,
        valid_until=TERM_END,
        note="甲信内嵌活动插图的校内教学使用权",
    )


def grant_shared_yihe() -> Grant:
    """Second grant over a real, publicly fetched illustration."""
    return Grant(
        grant_id="G-1002",
        asset_key=KEY_SHARED,
        licensee="school_yihe",
        issued_by=ISSUER,
        uses=("lesson_courseware",),
        grades=(7, 9),
        courseware_formats=(FMT_MODERN, FMT_LEGACY),
        issued_on=TERM_START,
        valid_until=TERM_END,
        note="本期公共插图的备课使用权",
    )


def grant_inline_promo_beilin() -> Grant:
    """Same *kind* of right, but for another school and senior-high only."""
    return Grant(
        grant_id="G-2001",
        asset_key=KEY_INLINE_PROMO,
        licensee="school_beilin",
        issued_by=ISSUER,
        uses=("lesson_courseware", "classroom_display"),
        grades=(10, 12),
        courseware_formats=(FMT_MODERN,),
        issued_on=TERM_START,
        valid_until=TERM_END,
        note="同一张内嵌图，但仅授权北林附中高中年级",
    )


def grant_late_shared_yihe() -> Grant:
    """The grant whose paperwork is completed half a day late."""
    return Grant(
        grant_id="G-1003",
        asset_key=KEY_A_ONLY,
        licensee="school_yihe",
        issued_by=ISSUER,
        uses=("lesson_courseware", "classroom_display"),
        grades=(7, 9),
        courseware_formats=(FMT_MODERN,),
        issued_on=DAY_LATE,          # only exists from the afternoon onward
        valid_until=TERM_END,
        note="许可晚半天才补全：上午的认证课包不得包含本图",
    )


def build_catalog(*, include_late: bool = False) -> LicenseCatalog:
    """The library's licence catalog, optionally with the late grant added."""
    grants = [
        grant_inline_promo_yihe(),
        grant_shared_yihe(),
        grant_inline_promo_beilin(),
    ]
    if include_late:
        grants.append(grant_late_shared_yihe())
    return LicenseCatalog(grants)


def grants_for_full_pack(*, include_late: bool = False) -> list[Grant]:
    """Grants offered to the normal new school (Yihe)."""
    grants = [grant_inline_promo_yihe(), grant_shared_yihe()]
    if include_late:
        grants.append(grant_late_shared_yihe())
    return grants
