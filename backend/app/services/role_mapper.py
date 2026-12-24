"""Whole-token, alias-scored role family mapper & vacancy extractor for P6 real job ingestion.

Replaces the naive substring matcher (J-3):
- Never uses substring tests like `"ml" in title` (so "HTML Developer" / "XML Engineer" never match ML).
- Scores exact alias match (+10), fuzzy alias >= 88 (+6), whole-token title overlap (+2 each),
  required skill hits (+3 each, capped at 9), preferred skill hits (+1 each, capped at 4).
- Requires score >= ROLE_MAPPER_MIN_SCORE (default 6.0) AND margin over runner-up >= ROLE_MAPPER_MIN_MARGIN (default 2.0).
- Returns (None, score, "unmapped") otherwise — never forces a posting onto the first role.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from backend.app.config import settings

try:
    from rapidfuzz.fuzz import ratio as _rf_ratio  # type: ignore

    def _fuzzy_ratio(a: str, b: str) -> float:
        return float(_rf_ratio(a, b))
except Exception:
    def _fuzzy_ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0


_SENIORITY_WORDS = {
    "sr", "senior", "jr", "junior", "lead", "principal", "staff", "associate",
    "entry", "fresher", "intern", "trainee", "graduate", "architect", "head",
    "l1", "l2", "l3", "i", "ii", "iii", "iv", "exp", "experienced",
}

_NON_TECH_EXCLUSIONS = {
    "data entry", "telecaller", "telesales", "sales executive", "sales manager",
    "business development", "receptionist", "accountant", "cashier", "driver",
    "delivery boy", "store manager", "hr recruiter", "talent acquisition",
    "customer care", "bpo", "voice process", "digital marketing", "content writer",
    "copywriter", "graphic designer", "video editor", "civil engineer", "mechanical engineer",
    "electrical engineer", "pharmacist", "nurse", "doctor", "chef",
}

_STOP_TITLE_TOKENS = {
    "and", "or", "the", "of", "for", "with", "in", "at", "to", "a", "an",
    "engineer", "developer", "analyst", "specialist", "scientist", "manager",
    "consultant", "executive", "officer", "administrator", "admin", "expert",
    "professional", "member", "team", "remote", "hybrid", "india", "bangalore",
    "bengaluru", "hyderabad", "pune", "mumbai", "delhi", "chennai", "noida", "gurgaon",
}

_INDIA_CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "blr": "Bengaluru",
    "hyderabad": "Hyderabad",
    "secunderabad": "Hyderabad",
    "pune": "Pune",
    "mumbai": "Mumbai",
    "navi mumbai": "Mumbai",
    "thane": "Mumbai",
    "delhi": "Delhi-NCR",
    "new delhi": "Delhi-NCR",
    "noida": "Delhi-NCR",
    "greater noida": "Delhi-NCR",
    "gurgaon": "Delhi-NCR",
    "gurugram": "Delhi-NCR",
    "ncr": "Delhi-NCR",
    "chennai": "Chennai",
    "madras": "Chennai",
    "kolkata": "Kolkata",
    "calcutta": "Kolkata",
    "ahmedabad": "Ahmedabad",
    "gandhinagar": "Ahmedabad",
}

_VACANCY_PATTERN = re.compile(
    r"\b(\d{1,4})\s+(?:openings?|vacancies|vacancy|positions?|hiring slots?|seats?)\b",
    re.IGNORECASE,
)


@dataclass
class MappingResult:
    role_family_id: Optional[str]
    score: float
    method: str


def normalize_title(title: str) -> str:
    """Lowercase, strip punctuation/seniority tokens, collapse whitespace."""
    if not title:
        return ""
    raw = re.sub(r"[^a-z0-9+#.\s/]", " ", title.lower())
    # Preserve tokens like "c++", "c#", "node.js", "l1", "l2"
    tokens = []
    for tok in re.split(r"[\s/]+", raw):
        clean = tok.strip(".-")
        if not clean:
            continue
        if clean in _SENIORITY_WORDS:
            continue
        tokens.append(clean)
    return " ".join(tokens).strip()


def tokenize_whole(text: str) -> Set[str]:
    """Extract whole word tokens (never substring matching)."""
    if not text:
        return set()
    return {
        t.strip(".-")
        for t in re.split(r"[^a-z0-9+#.]+", text.lower())
        if t.strip(".-")
    }


def extract_vacancies_stated(text: str) -> Optional[int]:
    """Extract explicitly stated vacancy count (1..5000) or return None."""
    if not text:
        return None
    for match in _VACANCY_PATTERN.finditer(text):
        val = int(match.group(1))
        if 1 <= val <= 5000:
            return val
    return None


def normalize_city(raw_location: str) -> Optional[str]:
    """Map Indian city variants (e.g. Bangalore/Gurgaon/Noida) to canonical city labels."""
    if not raw_location:
        return None
    low = raw_location.lower()
    # Check multi-word aliases first
    for alias, canonical in sorted(_INDIA_CITY_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return canonical
    # Otherwise keep first comma segment if short & clean
    first = raw_location.split(",")[0].strip()
    if first and first.lower() not in {"remote", "anywhere", "worldwide", "india", "in"}:
        return first[:80]
    return None


def _normalize_skill_set(skills: Iterable[str]) -> Set[str]:
    return {str(s).strip().lower() for s in (skills or []) if str(s).strip()}


def map_role_family(
    title: str,
    skills: Sequence[str],
    families: Sequence[Dict[str, Any]],
    *,
    min_score: Optional[float] = None,
    min_margin: Optional[float] = None,
) -> MappingResult:
    """Score each role family using whole-token + alias + skill rules. Never forces a match."""
    if not title or not families:
        return MappingResult(None, 0.0, "unmapped")

    raw_low = title.lower()
    if any(excl in raw_low for excl in _NON_TECH_EXCLUSIONS):
        return MappingResult(None, 0.0, "excluded_non_tech")

    norm_title = normalize_title(title)
    if not norm_title:
        return MappingResult(None, 0.0, "unmapped")

    title_tokens = tokenize_whole(norm_title)
    raw_tokens = tokenize_whole(raw_low)
    skill_set = _normalize_skill_set(skills)

    threshold = float(min_score if min_score is not None else settings.ROLE_MAPPER_MIN_SCORE)
    margin = float(min_margin if min_margin is not None else settings.ROLE_MAPPER_MIN_MARGIN)

    scored: List[Tuple[float, str, str]] = []

    for fam in families:
        fam_id = str(fam.get("id") or "")
        if not fam_id:
            continue
        display_name = str(fam.get("display_name") or "")
        aliases = [str(a) for a in (fam.get("aliases") or fam.get("aliases_json") or []) if a]
        req_skills = [str(s) for s in (fam.get("skills_required") or fam.get("skills_required_json") or []) if s]
        pref_skills = [str(s) for s in (fam.get("skills_preferred") or fam.get("skills_preferred_json") or []) if s]

        score = 0.0
        method_parts: List[str] = []

        # 1. Exact alias or display-name phrase match (+10)
        phrase_candidates = [display_name] + aliases
        exact_hit = False
        best_fuzzy = 0.0
        for phrase in phrase_candidates:
            p_norm = normalize_title(phrase)
            p_raw_norm = re.sub(r"[^a-z0-9+#.\s]", " ", phrase.lower()).strip()
            p_norm_meaningful = [t for t in tokenize_whole(p_norm) if t not in _STOP_TITLE_TOKENS]
            # Only use seniority-stripped alias match when at least one non-generic token remains
            # (prevents "principal engineer" -> "engineer" matching every "* Engineer" title!).
            if p_norm and p_norm_meaningful:
                if p_norm == norm_title or re.search(rf"(?<![a-z0-9]){re.escape(p_norm)}(?![a-z0-9])", norm_title):
                    exact_hit = True
                    break
                sim = _fuzzy_ratio(norm_title, p_norm)
                if sim > best_fuzzy:
                    best_fuzzy = sim
            if p_raw_norm and re.search(rf"(?<![a-z0-9]){re.escape(p_raw_norm)}(?![a-z0-9])", raw_low):
                exact_hit = True
                break

        if exact_hit:
            score += 10.0
            method_parts.append("exact_alias")
        elif best_fuzzy >= 88.0:
            score += 6.0
            method_parts.append(f"fuzzy_alias({best_fuzzy:.0f})")

        # 2. Whole-token overlap with display name & alias non-stop tokens (+2 each, capped at 6)
        fam_tokens: Set[str] = set()
        for phrase in phrase_candidates:
            fam_tokens.update(t for t in tokenize_whole(normalize_title(phrase)) if t not in _STOP_TITLE_TOKENS and len(t) >= 2)
        overlap = (title_tokens | raw_tokens) & fam_tokens
        if overlap:
            tok_pts = min(6.0, 2.0 * len(overlap))
            score += tok_pts
            method_parts.append(f"tokens({','.join(sorted(overlap)[:3])})")

        # 3. Required skill hits (+3 each, capped at 9)
        req_hits = sum(1 for s in req_skills if s.lower() in skill_set)
        if req_hits:
            score += min(9.0, 3.0 * req_hits)
            method_parts.append(f"req_skills({req_hits})")

        # 4. Preferred skill hits (+1 each, capped at 4)
        pref_hits = sum(1 for s in pref_skills if s.lower() in skill_set)
        if pref_hits:
            score += min(4.0, float(pref_hits))
            method_parts.append(f"pref_skills({pref_hits})")

        if score > 0.0:
            scored.append((score, fam_id, "+".join(method_parts) or "score"))

    if not scored:
        return MappingResult(None, 0.0, "unmapped")

    scored.sort(key=lambda x: (-x[0], x[1]))
    top_score, top_id, top_method = scored[0]
    runner_up_score = scored[1][0] if len(scored) > 1 else 0.0

    if top_score < threshold:
        return MappingResult(None, round(top_score, 2), "below_threshold")
    if len(scored) > 1 and (top_score - runner_up_score) < margin:
        return MappingResult(None, round(top_score, 2), "ambiguous_margin")

    return MappingResult(top_id, round(top_score, 2), top_method)
