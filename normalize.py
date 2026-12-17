"""Normalization helpers used to compare website data with CRM data."""
import re
from difflib import SequenceMatcher

_STREET_WORDS = {
    "st": "street", "rd": "road", "ave": "avenue", "av": "avenue", "dr": "drive", "ln": "lane",
    "blvd": "boulevard", "pk": "pike", "pke": "pike", "ct": "court", "pl": "place", "hwy": "highway",
    "pkwy": "parkway", "cir": "circle", "ter": "terrace", "trl": "trail",
    "n": "north", "s": "south", "e": "east", "w": "west",
    "nw": "northwest", "ne": "northeast", "sw": "southwest", "se": "southeast",
}


def street(value: str) -> str:
    """'4850 NW Sylvania Ave' and '4850 Northwest Sylvania Avenue' -> same string."""
    tokens = re.sub(r"[^a-z0-9 ]", " ", (value or "").lower()).split()
    return " ".join(_STREET_WORDS.get(t, t) for t in tokens)


def is_po_box(value: str) -> bool:
    return bool(re.match(r"\s*p\.?\s*o\.?\s*box", value or "", re.I))


def zip5(value: str) -> str:
    return re.sub(r"\D", "", value or "")[:5]


def city(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def phone(value: str) -> str:
    return re.sub(r"\D", "", value or "")[-10:]


def person(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def name(value: str) -> str:
    v = (value or "").lower().replace("&", " and ")
    v = re.sub(r"[^a-z0-9 ]", " ", v)
    v = v.replace("centre", "center").replace("health care", "healthcare").replace("rehab ", "rehabilitation ")
    return " ".join(v.split())


def name_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, name(a), name(b)).ratio()


_BRAND_WORDS = {"bellhaven", "of", "at", "the", "and"}


def core_name_similarity(a: str, b: str) -> float:
    """Similarity without brand/filler words, so 'Bellhaven of X' vs 'Bellhaven of Y' isn't a near-match."""
    core = lambda v: " ".join(t for t in name(v).split() if t not in _BRAND_WORDS)
    return SequenceMatcher(None, core(a), core(b)).ratio()


# --- Care offerings --------------------------------------------------------
# Website badge -> CRM care_type value.
CARE_MAP = {
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "assisted living": "Assisted Living",
    "independent living": "Independent Living",
}

# When a community offers several levels of care, care_type holds the highest one
# (the most clinical / staffing-intensive), and the full list goes in the note.
CARE_RANK = ["Skilled Nursing", "Memory Care", "Assisted Living", "Independent Living"]


def map_care(offerings: list[str]) -> tuple[str | None, list[str], list[str]]:
    """Return (primary care_type, all mapped care types in rank order, unmapped badges)."""
    mapped, unknown = [], []
    for badge in offerings:
        value = CARE_MAP.get(badge.strip().lower())
        if value:
            if value not in mapped:
                mapped.append(value)
        else:
            unknown.append(badge)
    mapped.sort(key=CARE_RANK.index)
    return (mapped[0] if mapped else None), mapped, unknown
