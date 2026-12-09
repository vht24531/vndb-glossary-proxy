"""VNDB Kana API client and character model."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

API = "https://api.vndb.org/kana"
USER_AGENT = "vndb-glossary-proxy (+https://github.com/vht24531/vndb-glossary-proxy)"

CHARACTER_FIELDS = (
    "name, original, aliases, gender, sex, vns{role,spoiler}, "
    "traits{name,group_name,spoiler,sexual}"
)

_VID_RE = re.compile(r"(?:^|vndb\.org/)v?(\d+)/?$", re.IGNORECASE)


class VndbError(RuntimeError):
    pass


def normalize_vid(value: str) -> str:
    """Accept 'v123', '123', 'V123' or a vndb.org URL; return 'v123'."""
    m = _VID_RE.search(value.strip())
    if not m:
        raise ValueError(f"not a VNDB id: {value!r} (expected e.g. v12345)")
    return f"v{int(m.group(1))}"


def _post(endpoint: str, payload: dict, retries: int = 3, timeout: float = 30) -> dict:
    data = json.dumps(payload).encode("utf-8")
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            f"{API}/{endpoint}",
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503) and attempt < retries:
                time.sleep(2**attempt * 2)
                continue
            body = e.read().decode("utf-8", "replace")[:300]
            raise VndbError(f"VNDB {endpoint}: HTTP {e.code}: {body}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(2**attempt)
                continue
            raise VndbError(f"VNDB {endpoint}: {e}") from e
    raise AssertionError("unreachable")


def fetch_vn(vid: str) -> dict:
    """Return {'id', 'title', 'alttitle'} for a VN, or raise VndbError if unknown."""
    res = _post("vn", {"filters": ["id", "=", vid], "fields": "title, alttitle"})
    if not res.get("results"):
        raise VndbError(f"VN {vid} not found on VNDB")
    return res["results"][0]


def fetch_characters(vid: str) -> list[dict]:
    """Fetch all raw character records linked to a VN (paginated)."""
    out: list[dict] = []
    page = 1
    while True:
        res = _post(
            "character",
            {
                "filters": ["vn", "=", ["id", "=", vid]],
                "fields": CHARACTER_FIELDS,
                "results": 100,
                "page": page,
                "sort": "id",
            },
        )
        out.extend(res.get("results", []))
        if not res.get("more"):
            return out
        page += 1


# ---------------------------------------------------------------- model

ROLE_ORDER = {"main": 0, "primary": 1, "side": 2, "appears": 3}

GENDER_LABELS = {
    "m": "male, he/him",
    "f": "female, she/her",
    "o": "non-binary, they/them",
    # "a" (ambiguous) and "b"/"n" from the sex field: no reliable pronoun
}

# Role traits that tell the model how characters refer to / address each
# other (kinship, hierarchy). Everything else in "Role" (Student, Classmate,
# Tenth Grader, ...) is noise for translation.
_ROLE_KEYWORDS = (
    "brother",
    "sister",
    "father",
    "mother",
    "son",
    "daughter",
    "aunt",
    "uncle",
    "niece",
    "nephew",
    "cousin",
    "grand",
    "husband",
    "wife",
    "fianc",
    "twin",
    "parent",
    "guardian",
    "ward",
    "teacher",
    "senpai",
    "kouhai",
    "maid",
    "butler",
    "master",
    "servant",
    "boss",
    "childhood friend",
    "imouto",
    "onee",
    "onii",
    "princess",
    "prince",
    "king",
    "queen",
    "lord",
    "lady",
    "president",
    "captain",
    "priest",
    "miko",
    "nun",
)
_ROLE_RE = re.compile(r"\b(?:" + "|".join(map(re.escape, _ROLE_KEYWORDS)) + r")", re.IGNORECASE)


@dataclass
class Character:
    id: str
    name: str  # romanized, as on VNDB
    original: str  # original script, family/given separated by a space
    role: str = "appears"
    gender: str | None = None  # m/f/o/a
    aliases: list[str] = field(default_factory=list)
    personality: list[str] = field(default_factory=list)
    relations: list[str] = field(default_factory=list)

    @property
    def gender_label(self) -> str | None:
        return GENDER_LABELS.get(self.gender or "")


def _pick(pair, spoilers: int):
    """VNDB gender/sex: null or [apparent, real]. Real is a spoiler."""
    if not isinstance(pair, list) or not pair:
        return None
    if spoilers >= 2 and len(pair) > 1 and pair[1]:
        return pair[1]
    return pair[0]


def parse_character(raw: dict, vid: str, spoilers: int = 0) -> Character | None:
    """Build a Character; returns None if this VN's link is above the spoiler level."""
    links = [v for v in raw.get("vns") or [] if v.get("id") == vid]
    if links and min(v.get("spoiler", 0) for v in links) > spoilers:
        return None
    role = min(
        (v.get("role", "appears") for v in links),
        key=lambda r: ROLE_ORDER.get(r, 9),
        default="appears",
    )

    gender = _pick(raw.get("gender"), spoilers)
    if gender is None:
        sex = _pick(raw.get("sex"), spoilers)
        gender = sex if sex in ("m", "f") else None

    personality, relations = [], []
    for t in raw.get("traits") or []:
        if t.get("sexual") or t.get("spoiler", 0) > spoilers:
            continue
        name, group = t.get("name") or "", t.get("group_name")
        if group == "Personality":
            personality.append(name)
        elif group == "Role" and _ROLE_RE.search(name):
            relations.append(name)

    return Character(
        id=raw.get("id", ""),
        name=(raw.get("name") or "").strip(),
        original=(raw.get("original") or "").strip(),
        role=role,
        gender=gender,
        aliases=[a.strip() for a in raw.get("aliases") or [] if a and a.strip()],
        personality=personality,
        relations=relations,
    )


def parse_characters(raws: list[dict], vid: str, spoilers: int = 0) -> list[Character]:
    chars = [c for r in raws if (c := parse_character(r, vid, spoilers))]
    chars.sort(key=lambda c: (ROLE_ORDER.get(c.role, 9), c.id))
    return chars
