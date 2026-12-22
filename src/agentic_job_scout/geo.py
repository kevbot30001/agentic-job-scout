"""Where a posting is: country codes and remote status from free-text locations.

Location strings vary wildly ("SG, Singapore", "San Francisco, CA", "Remote -
US", "2 Locations", "Singapore Suntec Tower"). This is a small, explicit
gazetteer: when it cannot tell, it says so (country None) and the posting is
kept and flagged rather than guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

COUNTRIES: dict[str, str] = {
    "singapore": "SG",
    "sg": "SG",
    "sgp": "SG",
    "united states": "US",
    "united states of america": "US",
    "usa": "US",
    "us": "US",
    "u.s.": "US",
    "america": "US",
    "united kingdom": "GB",
    "uk": "GB",
    "england": "GB",
    "scotland": "GB",
    "gbr": "GB",
    "great britain": "GB",
    "canada": "CA",
    "can": "CA",
    "germany": "DE",
    "deutschland": "DE",
    "deu": "DE",
    "france": "FR",
    "fra": "FR",
    "ireland": "IE",
    "irl": "IE",
    "netherlands": "NL",
    "the netherlands": "NL",
    "nld": "NL",
    "switzerland": "CH",
    "che": "CH",
    "spain": "ES",
    "esp": "ES",
    "italy": "IT",
    "poland": "PL",
    "sweden": "SE",
    "denmark": "DK",
    "norway": "NO",
    "finland": "FI",
    "belgium": "BE",
    "austria": "AT",
    "portugal": "PT",
    "czechia": "CZ",
    "czech republic": "CZ",
    "romania": "RO",
    "greece": "GR",
    "estonia": "EE",
    "israel": "IL",
    "isr": "IL",
    "india": "IN",
    "ind": "IN",
    "japan": "JP",
    "jpn": "JP",
    "south korea": "KR",
    "korea": "KR",
    "kor": "KR",
    "china": "CN",
    "chn": "CN",
    "hong kong": "HK",
    "hkg": "HK",
    "taiwan": "TW",
    "twn": "TW",
    "australia": "AU",
    "aus": "AU",
    "new zealand": "NZ",
    "malaysia": "MY",
    "mys": "MY",
    "indonesia": "ID",
    "idn": "ID",
    "thailand": "TH",
    "tha": "TH",
    "vietnam": "VN",
    "viet nam": "VN",
    "vnm": "VN",
    "philippines": "PH",
    "phl": "PH",
    "united arab emirates": "AE",
    "uae": "AE",
    "saudi arabia": "SA",
    "brazil": "BR",
    "bra": "BR",
    "mexico": "MX",
    "mex": "MX",
    "argentina": "AR",
    "colombia": "CO",
    "chile": "CL",
    "south africa": "ZA",
    "nigeria": "NG",
    "kenya": "KE",
    "egypt": "EG",
    "turkey": "TR",
    "türkiye": "TR",
}

CITIES: dict[str, str] = {
    "san francisco": "US",
    "new york": "US",
    "new york city": "US",
    "nyc": "US",
    "seattle": "US",
    "bellevue": "US",
    "redmond": "US",
    "mountain view": "US",
    "palo alto": "US",
    "menlo park": "US",
    "sunnyvale": "US",
    "santa clara": "US",
    "san jose": "US",
    "cupertino": "US",
    "los angeles": "US",
    "san diego": "US",
    "boston": "US",
    "cambridge, ma": "US",
    "austin": "US",
    "chicago": "US",
    "denver": "US",
    "atlanta": "US",
    "washington": "US",
    "washington, dc": "US",
    "pittsburgh": "US",
    "portland": "US",
    "miami": "US",
    "dallas": "US",
    "houston": "US",
    "phoenix": "US",
    "salt lake city": "US",
    "boulder": "US",
    "raleigh": "US",
    "durham": "US",
    "london": "GB",
    "cambridge": "GB",
    "oxford": "GB",
    "edinburgh": "GB",
    "manchester": "GB",
    "toronto": "CA",
    "montreal": "CA",
    "vancouver": "CA",
    "waterloo": "CA",
    "ottawa": "CA",
    "berlin": "DE",
    "munich": "DE",
    "hamburg": "DE",
    "paris": "FR",
    "dublin": "IE",
    "amsterdam": "NL",
    "zurich": "CH",
    "zürich": "CH",
    "geneva": "CH",
    "madrid": "ES",
    "barcelona": "ES",
    "warsaw": "PL",
    "stockholm": "SE",
    "copenhagen": "DK",
    "lisbon": "PT",
    "tel aviv": "IL",
    "bangalore": "IN",
    "bengaluru": "IN",
    "hyderabad": "IN",
    "pune": "IN",
    "mumbai": "IN",
    "new delhi": "IN",
    "gurgaon": "IN",
    "gurugram": "IN",
    "chennai": "IN",
    "noida": "IN",
    "tokyo": "JP",
    "osaka": "JP",
    "seoul": "KR",
    "beijing": "CN",
    "shanghai": "CN",
    "shenzhen": "CN",
    "hangzhou": "CN",
    "taipei": "TW",
    "sydney": "AU",
    "melbourne": "AU",
    "auckland": "NZ",
    "kuala lumpur": "MY",
    "penang": "MY",
    "jakarta": "ID",
    "bangkok": "TH",
    "ho chi minh city": "VN",
    "hanoi": "VN",
    "manila": "PH",
    "dubai": "AE",
    "abu dhabi": "AE",
    "sao paulo": "BR",
    "são paulo": "BR",
    "mexico city": "MX",
}

US_STATES = {
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
}
CANADA_PROVINCES = {"ON", "BC", "QC", "AB", "MB", "NS", "SK", "NB", "NL", "PE"}
WORLDWIDE = re.compile(r"\b(?:anywhere|worldwide|global(?:ly)?|work from anywhere)\b", re.I)
REMOTE = re.compile(r"\b(?:remote|telecommute|work from home|wfh|distributed)\b", re.I)
REGIONS: dict[str, tuple[str, ...]] = {
    "emea": ("GB", "DE", "FR", "IE", "NL", "CH", "ES", "IT", "PL", "SE", "DK", "IL", "AE"),
    "europe": ("GB", "DE", "FR", "IE", "NL", "CH", "ES", "IT", "PL", "SE", "DK", "PT", "BE"),
    "apac": ("SG", "AU", "JP", "KR", "IN", "HK", "TW", "MY", "ID", "TH", "VN", "PH", "NZ"),
    "asia": ("SG", "JP", "KR", "IN", "HK", "TW", "MY", "ID", "TH", "VN", "PH", "CN"),
    "southeast asia": ("SG", "MY", "ID", "TH", "VN", "PH"),
    "north america": ("US", "CA"),
    "americas": ("US", "CA", "MX", "BR", "AR", "CO", "CL"),
    "latam": ("MX", "BR", "AR", "CO", "CL"),
}


@dataclass(frozen=True, slots=True)
class Place:
    label: str
    countries: tuple[str, ...]  # empty = unknown
    remote: bool
    worldwide: bool = False

    def to_json(self) -> dict[str, object]:
        return {
            "label": self.label,
            "countries": list(self.countries),
            "remote": self.remote,
            "worldwide": self.worldwide,
        }


def _clean(label: str) -> str:
    return " ".join(label.replace("\u00a0", " ").split())


def countries_in(label: str) -> tuple[str, ...]:
    text = _clean(label)
    lowered = text.lower()
    found: list[str] = []

    def add(code: str) -> None:
        if code not in found:
            found.append(code)

    for name, code in sorted(CITIES.items(), key=lambda kv: -len(kv[0])):
        if re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", lowered):
            add(code)
    tokens = [token.strip() for token in re.split(r"[,;/|()\-–—]+", text) if token.strip()]
    for token in tokens:
        low = token.lower().strip(". ")
        if low in COUNTRIES:
            add(COUNTRIES[low])
        elif token.strip() in US_STATES and len(tokens) > 1:
            add("US")
        elif token.strip() in CANADA_PROVINCES and len(tokens) > 1:
            add("CA")
    for name, code in sorted(COUNTRIES.items(), key=lambda kv: -len(kv[0])):
        if len(name) > 3 and re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", lowered):
            add(code)
    for region, codes in REGIONS.items():
        if re.search(r"(?<![a-z])" + re.escape(region) + r"(?![a-z])", lowered):
            for code in codes:
                add(code)
    return tuple(found)


def parse_place(label: str, *, workplace: str | None = None) -> Place:
    text = _clean(label)
    remote = bool(REMOTE.search(text)) or (workplace or "").lower() == "remote"
    worldwide = remote and bool(WORLDWIDE.search(text))
    return Place(label=text, countries=countries_in(text), remote=remote, worldwide=worldwide)


def parse_places(labels: list[str] | tuple[str, ...], *, workplace: str | None) -> list[Place]:
    places = [parse_place(label, workplace=workplace) for label in labels if _clean(label)]
    if not places and (workplace or "").lower() == "remote":
        places = [Place(label="Remote", countries=(), remote=True)]
    return places
