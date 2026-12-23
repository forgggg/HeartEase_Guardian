"""Canonical academic periods shared by the Excel and JSON data sources."""
import re

_SEASONS = {"spring": "1", "autumn": "2"}


def normalize_term(term: str) -> str:
    cleaned = term.strip().lower()
    match = re.fullmatch(r"(\d{4})-(spring|autumn)", cleaned)
    if not match:
        return cleaned
    year, season = match.groups()
    return f"{year}-{_SEASONS[season]}"


def term_key(term: str) -> tuple[int, int, str]:
    """Sort semesters by year and season, keeping unknown labels behind dated terms."""
    normalized = normalize_term(term)
    match = re.fullmatch(r"(\d{4})(?:-([12]))?", normalized)
    if not match:
        return (0, 0, normalized)
    year, season = match.groups()
    return (int(year), int(season or 0), normalized)
