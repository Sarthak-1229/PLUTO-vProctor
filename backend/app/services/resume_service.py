"""Resume parsing, section extraction, layered skill detection, and fit scoring service.

Implements Section 5.2 of docs/spec/5a-jobs-resume-questions.md.
"""
from __future__ import annotations

import io
import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.app.algorithms.edit_distance import is_fuzzy_match
from backend.app.algorithms.interval_ops import merge_intervals, total_duration
from backend.app.algorithms.trie import Trie
from backend.app.config import settings

logger = logging.getLogger("pluto.resume_service")

TAXONOMY_FILE = settings.APP_DIR / "data" / "skills_taxonomy.json"
MODEL_PATH = settings.PROCESSED_DATA_DIR / "models" / "screening_model.joblib"

DEGREE_RANKS = {
    "phd": 4,
    "doctorate": 4,
    "bachelor": 2,
    "b.s.": 2,
    "b.sc": 2,
    "b.tech": 2,
    "b tech": 2,
    "b.e.": 2,
    "b.e": 2,
    "bca": 2,
    "bsc": 2,
    "master": 3,
    "m.s.": 3,
    "m.sc": 3,
    "m.tech": 3,
    "m tech": 3,
    "m.e.": 3,
    "m.e": 3,
    "mca": 3,
    "msc": 3,
    "diploma": 1,
    "associate": 1,
}

MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12
}


class ResumeService:
    """Core service for resume text extraction, NLP parsing, and candidate screening."""

    def __init__(self):
        self.taxonomy: List[Dict[str, Any]] = []
        self.skill_trie = Trie()
        self.canonical_skills: Dict[str, str] = {}  # alias/kw -> canonical name
        self._model_lock = threading.Lock()
        self._model_loaded = False
        self._screening_model = None
        self._load_taxonomy()

    @property
    def screening_model(self) -> Any:
        """Thread-safe on-demand accessor for the screening model."""
        return self.get_screening_model()

    @screening_model.setter
    def screening_model(self, model: Any) -> None:
        with self._model_lock:
            self._screening_model = model
            self._model_loaded = True

    def get_screening_model(self) -> Any:
        """Thread-safely load screening model on first demand."""
        if not self._model_loaded:
            with self._model_lock:
                if not self._model_loaded:
                    if MODEL_PATH.exists():
                        try:
                            import joblib
                            self._screening_model = joblib.load(MODEL_PATH)
                            logger.info("Successfully loaded screening model from %s", MODEL_PATH)
                        except Exception as e:
                            logger.warning("Could not load screening model from %s: %s", MODEL_PATH, e)
                            self._screening_model = None
                    else:
                        self._screening_model = None
                    self._model_loaded = True
        return self._screening_model

    def _load_model(self):
        """Backward-compatible hook that triggers screening model loading."""
        return self.get_screening_model()

    def _load_taxonomy(self):
        if TAXONOMY_FILE.exists():
            with open(TAXONOMY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                self.taxonomy = data.get("skills", [])

            # Pass 1: canonical names always win
            for s in self.taxonomy:
                canonical = s["name"]
                key = canonical.lower()
                self.skill_trie.insert(key)
                self.canonical_skills[key] = canonical

            # Pass 2: explicit aliases fill unoccupied keys only.
            # NOTE: Generic taxonomy `keywords` (e.g. "dashboard", "bi", "networking", "audit")
            # are intentionally NOT loaded as exact skill triggers to avoid false positives.
            for s in self.taxonomy:
                canonical = s["name"]
                for alias in s.get("aliases", []):
                    key = alias.lower().strip()
                    if not key:
                        continue
                    self.skill_trie.insert(key)
                    self.canonical_skills.setdefault(key, canonical)

    def extract_text(self, file_bytes: bytes, filename: str) -> str:
        """Extract clean text from PDF, DOCX, or plain text bytes."""
        fn_low = filename.lower()
        text = ""

        if fn_low.endswith(".pdf"):
            import pdfplumber
            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                pages_text = [page.extract_text() or "" for page in pdf.pages]
                text = "\n".join(pages_text)
            if len(text.strip()) < 30:
                try:
                    from backend.app.services.catalyst_zia import ocr_file_with_zia
                    ocr_text = ocr_file_with_zia(file_bytes, suffix=".pdf")
                    if ocr_text:
                        text = ocr_text
                except Exception:
                    pass
        elif fn_low.endswith(".docx"):
            import docx
            doc = docx.Document(io.BytesIO(file_bytes))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    for cell in row.cells:
                        if cell.text.strip():
                            paragraphs.append(cell.text.strip())
            text = "\n".join(paragraphs)
        else:
            # Fallback as plain text
            text = file_bytes.decode("utf-8", errors="ignore")

        # Normalize line breaks and spaces
        text = re.sub(r"\r\n|\r", "\n", text)
        return text.strip()

    def segment_sections(self, text: str) -> Dict[str, str]:
        """Segment resume into major sections (Skills, Experience, Education, Projects, Other)."""
        sections = {
            "header": "",
            "summary": "",
            "skills": "",
            "experience": "",
            "education": "",
            "projects": "",
            "other": "",
        }

        # Heading patterns (ordered specific-first, trailing punctuation stripped before matching)
        patterns = [
            (r"(?i)^(?:technical\s+skills|skills|technologies|tech\s+stack|core\s+competencies|competencies|key\s+expertise|areas?\s+of\s+expertise|expertise|tools\s*(?:and|&)\s*technologies|programming\s+languages)\b", "skills"),
            (r"(?i)^(?:work\s+experience|professional\s+experience|employment\s+history|work\s+history|career\s+history|relevant\s+experience|experience|internships?\s*(?:and|&)\s*training|training\s*(?:and|&)\s*internships?|industrial\s+training|internships?|training)\b", "experience"),
            (r"(?i)^(?:educational\s+qualifications|education|academic\s+background|academics|qualifications)\b", "education"),
            (r"(?i)^(?:academic\s+projects|key\s+projects|personal\s+projects|selected\s+projects|major\s+projects|projects)\b", "projects"),
            (r"(?i)^(?:professional\s+summary|executive\s+summary|career\s+objective|summary|profile|about\s+me|objective)\b", "summary"),
            (r"(?i)^(?:awards?\s*(?:and|&)\s*scholarships?|honors?\s*(?:and|&)\s*awards?|awards?|scholarships?|achievements?|assessments?\s*(?:and|&)\s*certifications?|courses?\s*(?:and|&)\s*certifications?|licenses?\s*(?:and|&)\s*certifications?|certifications?|licenses?|publications?|personal\s+interests?|interests?|hobbies|extracurricular(?:\s+activities)?|activities|volunteering|languages|references|declaration)\b", "other"),
        ]

        lines = text.split("\n")
        current_section = "header"
        section_lines: Dict[str, List[str]] = {k: [] for k in sections}

        for line in lines:
            line_str = line.strip()
            if not line_str:
                continue

            # Check if line matches a standalone section header (allow up to 60 chars, strip trailing colons/dashes)
            matched_sec = None
            cleaned_header = line_str.rstrip(":-–—| ").strip()
            if len(cleaned_header) <= 60 and "@" not in cleaned_header and "http" not in cleaned_header.lower():
                for pat, sec_name in patterns:
                    if re.fullmatch(pat, cleaned_header):
                        matched_sec = sec_name
                        break

            if matched_sec:
                current_section = matched_sec
            else:
                section_lines[current_section].append(line_str)

        for sec, lns in section_lines.items():
            sections[sec] = "\n".join(lns)

        return sections

    @staticmethod
    def _matches_skill_alias(alias: str, text_lower: str) -> bool:
        """Boundary-safe exact skill match that stops 'C++'/'C#' -> 'C' and 'foo.github.io' -> 'Git'."""
        if alias == "c":
            return bool(re.search(r"(?<![a-zA-Z0-9+#])c(?![a-zA-Z0-9+#])", text_lower))
        if alias == "github":
            return bool(re.search(r"(?<![a-zA-Z0-9])github(?![a-zA-Z0-9]|\.io\b)", text_lower))
        if alias == "go":
            # Avoid matching English verb "go" as Golang
            return False
        if len(alias) <= 2 and alias.isalpha():
            # Require strict non-dot/non-hyphen boundaries for 1-2 char aliases (e.g. 'r', 'ai', 'ml', 'ts', 'js')
            return bool(re.search(r"(?<![a-zA-Z0-9+#./-])" + re.escape(alias) + r"(?![a-zA-Z0-9+#./-])", text_lower))
        pattern = r"(?<![a-zA-Z0-9])" + re.escape(alias) + r"(?![a-zA-Z0-9])"
        return bool(re.search(pattern, text_lower))

    def extract_skills(self, text: str) -> List[str]:
        """Layered skill extraction: exact canonical/alias match -> strict fuzzy match."""
        found_canonical: Set[str] = set()
        text_lower = " " + text.lower() + " "

        # Layer 1: Exact canonical & alias boundary match
        for alias, canonical in self.canonical_skills.items():
            if self._matches_skill_alias(alias, text_lower):
                found_canonical.add(canonical)

        # Layer 2: Fuzzy match only for longer single-word canonical skill names (len >= 7)
        words = re.findall(r"\b[a-z]{6,20}\b", text_lower)
        fuzzy_candidates = [
            s["name"]
            for s in self.taxonomy
            if len(s["name"]) >= 7 and s["name"].isalpha()
        ]
        for w in set(words):
            for cname in fuzzy_candidates:
                name_low = cname.lower()
                if abs(len(w) - len(name_low)) <= 1 and is_fuzzy_match(w, name_low, max_distance=1):
                    found_canonical.add(cname)

        return sorted(list(found_canonical))

    def _extract_exact_skills(self, text: str) -> List[str]:
        """Return strictly exact/alias-boundary matched skills (no fuzzy matching)."""
        found_canonical: Set[str] = set()
        text_lower = " " + text.lower() + " "
        for alias, canonical in self.canonical_skills.items():
            if self._matches_skill_alias(alias, text_lower):
                found_canonical.add(canonical)
        return sorted(list(found_canonical))

    def validate_is_resume(
        self,
        raw_text: str,
        sections: Optional[Dict[str, str]] = None,
        filename: str = "",
        exact_skills: Optional[List[str]] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Validate that extracted document text genuinely resembles a candidate resume.

        Prevents arbitrary files (invoices, receipts, essays, source code, blank/binary dumps)
        from being scored as resumes.
        """
        text = (raw_text or "").strip()
        words = re.findall(r"\S+", text)
        word_count = len(words)
        if len(text) < 25 or word_count < 4:
            return (
                False,
                "This file contains too little readable text to be a resume. Please upload a valid PDF, DOCX, or TXT resume with your skills, education, or experience.",
                {"reason_code": "insufficient_text", "char_count": len(text), "word_count": word_count},
            )

        non_ws = re.sub(r"\s+", "", text)
        alpha_count = sum(1 for ch in non_ws if ch.isalpha())
        alpha_ratio = alpha_count / max(len(non_ws), 1)
        if alpha_ratio < 0.45:
            return (
                False,
                "This file does not appear to be a readable resume (too many numbers, symbols, or non-text characters).",
                {"reason_code": "low_alpha_ratio", "alpha_ratio": round(alpha_ratio, 3)},
            )

        stripped_head = text.lstrip()
        if stripped_head.startswith(("{", "[", "<?xml", "<!doctype html", "<html")):
            return (
                False,
                "Uploaded file appears to be structured data or markup (JSON/XML/HTML), not a resume.",
                {"reason_code": "structured_data_file"},
            )

        text_low = text.lower()
        heading_re = re.compile(
            r"(?im)^\s*(?:summary|professional summary|career objective|objective|profile|about me|"
            r"skills|technical skills|core competencies|competencies|technologies|tech stack|"
            r"experience|work experience|professional experience|employment history|work history|internships?|"
            r"education|academic background|qualifications|academics|"
            r"projects|academic projects|key projects|personal projects|"
            r"certifications?|licenses?|achievements?|awards?|publications?)\s*(?::|-|—|\||$)",
        )
        heading_matches = {m.group(0).strip().rstrip(":-—|").lower() for m in heading_re.finditer(text)}
        heading_count = len(heading_matches)

        # Reject obvious non-resume business documents (invoices, receipts, billing statements)
        invoice_terms = (
            "tax invoice", "invoice #", "invoice number", "bill to", "ship to",
            "subtotal", "amount due", "total due", "payment receipt", "order confirmation",
            "tracking number", "gstin", "vat number", "account statement", "balance due",
            "purchase order", "remit to", "invoice date",
        )
        invoice_hits = sum(1 for term in invoice_terms if term in text_low)
        if invoice_hits >= 2 and heading_count < 2:
            return (
                False,
                "Uploaded document appears to be an invoice, receipt, or billing statement rather than a resume.",
                {"reason_code": "non_resume_invoice", "invoice_hits": invoice_hits},
            )

        # Reject source code dumps
        code_line_re = re.compile(
            r"(?m)^\s*(?:def\s+\w+\(|class\s+\w+|import\s+\w+|from\s+[\w.]+\s+import|"
            r"function\s+\w+|const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=|"
            r"#include\s*<|public\s+static\s+|SELECT\s+.+\s+FROM\s+|package\s+[\w.]+;)"
        )
        code_hits = len(code_line_re.findall(text))
        brace_semi_lines = sum(1 for ln in text.splitlines() if ln.strip().endswith((";", "{", "}")))
        if (code_hits >= 3 or brace_semi_lines >= 6) and heading_count < 2:
            return (
                False,
                "Uploaded file appears to be source code or a technical config file rather than a resume.",
                {"reason_code": "non_resume_code", "code_hits": code_hits},
            )

        # Compute positive resume signal score
        signals: List[str] = []
        score = 0

        if heading_count > 0:
            pts = min(4, heading_count * 2)
            score += pts
            signals.append(f"headings:{heading_count}")

        has_email = bool(re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", text))
        has_phone = bool(re.search(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|\d{5}[\s.-]?\d{5})", text))
        has_profile_url = bool(re.search(r"\b(?:linkedin\.com|github\.com|gitlab\.com|portfolio)\b", text_low))
        if has_email or has_phone or has_profile_url:
            score += 2
            signals.append("contact_info")

        degree_re = re.compile(
            r"\b(?:bachelor|master|phd|doctorate|b\.?\s?tech|b\.?\s?e\.?|m\.?\s?tech|m\.?\s?s\.?|b\.?\s?s\.?|"
            r"bsc|msc|bca|mca|bba|mba|diploma|associate degree|university|college|cgpa|gpa|graduated|graduation)\b",
            re.IGNORECASE,
        )
        if degree_re.search(text):
            score += 2
            signals.append("education_credentials")

        has_dates = bool(
            re.search(
                r"\b(?:20\d{2}|19\d{2})\s*(?:-|–|—|to)\s*(?:20\d{2}|19\d{2}|present|current)\b",
                text,
                re.IGNORECASE,
            )
            or re.search(r"\b\d{1,2}\+?\s*(?:years?|yrs?)(?:\s+of)?\s+experience\b", text, re.IGNORECASE)
            or re.search(r"\b(?:intern|internship|software engineer|developer|analyst|consultant|manager|architect)\b", text_low)
        )
        if has_dates:
            score += 1
            signals.append("career_timeline_or_role")

        bullet_lines = sum(1 for ln in text.splitlines() if re.match(r"^\s*(?:[-*•▪●]|–)\s+\S+", ln))
        if bullet_lines >= 2:
            score += 1
            signals.append(f"bullets:{bullet_lines}")

        exact_hits = exact_skills if exact_skills is not None else self._extract_exact_skills(text)
        if len(exact_hits) >= 3:
            score += 2
            signals.append(f"exact_skills:{len(exact_hits)}")
        elif len(exact_hits) >= 2:
            score += 1
            signals.append(f"exact_skills:{len(exact_hits)}")

        # Require at least one strong resume anchor (heading, contact, or education) alongside score >= 3
        has_anchor = heading_count > 0 or has_email or has_profile_url or ("education_credentials" in signals)
        is_valid = score >= 3 and has_anchor
        details = {
            "signal_score": score,
            "signals": signals,
            "heading_count": heading_count,
            "word_count": word_count,
            "alpha_ratio": round(alpha_ratio, 3),
            "exact_skills_count": len(exact_hits),
        }
        if not is_valid:
            return (
                False,
                "This file does not look like a resume. Please upload a valid resume containing sections such as Skills, Education, Experience, or Contact Information.",
                {**details, "reason_code": "missing_resume_signals"},
            )
        return True, "", details

    def _to_year_float(self, year_str: str, month_str: Optional[str], day_str: Optional[str], *, is_end: bool = False) -> float:
        y = int(year_str)
        m = 1 if not month_str else MONTH_MAP.get(re.sub(r"[^a-z]", "", month_str.lower())[:3], 1)
        if day_str:
            d = max(1, min(31, int(day_str)))
            try:
                dt = datetime(y, m, d)
            except ValueError:
                dt = datetime(y, m, 28)
            day_of_year = dt.timetuple().tm_yday - 1
            return y + (day_of_year / 365.25)
        if month_str:
            # Month-only range: end month includes month span cleanly
            return y + ((m - 1) / 12.0) + (1.0 / 12.0 if is_end else 0.0)
        return float(y)

    def parse_experience_years(self, text: str) -> Tuple[float, List[Tuple[float, float]]]:
        """Extract exact date ranges (day/month/year), cap at today, merge overlaps, and sum years.

        CALLERS MUST pass only the experience/internship section (never education or full raw_text).
        """
        if not (text or "").strip():
            return 0.0, []

        now = datetime.now()
        current_year = now.year + ((now.timetuple().tm_yday - 1) / 365.25)
        intervals: List[Tuple[float, float]] = []
        used_spans: List[Tuple[int, int]] = []

        # Pattern 1: Day-Month-Year ranges, e.g. "09 Jul 2026 – 20 Jul 2026" or "Jul 09, 2026 - Jul 20, 2026"
        dmy_pattern = re.compile(
            r"\b(?:(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+|([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+)(20\d{2}|19\d{2})"
            r"\s*(?:-|–|—|to)\s*"
            r"(?:(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(20\d{2}|19\d{2})|([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(20\d{2}|19\d{2})|(present|current))\b",
            re.IGNORECASE,
        )
        for match in dmy_pattern.finditer(text):
            d1a, m1a, m1b, d1b, y1, d2a, m2a, y2a, m2b, d2b, y2b, pres = match.groups()
            start_y = self._to_year_float(y1, m1a or m1b, d1a or d1b)
            if pres:
                end_y = current_year
            else:
                end_y = self._to_year_float(y2a or y2b, m2a or m2b, d2a or d2b, is_end=True)
            if start_y > current_year:
                continue
            end_y = min(end_y, current_year)
            if end_y >= start_y and (end_y - start_y) <= 35:
                intervals.append((start_y, end_y))
                used_spans.append(match.span())

        # Pattern 2: Month-Year or Year-Year ranges, e.g. "Jan 2020 - Mar 2023" or "2019 - Present"
        date_pattern = re.compile(
            r"\b([A-Za-z]{3,9}\.?\s+)?(20\d{2}|19\d{2})\s*(?:-|–|—|to)\s*([A-Za-z]{3,9}\.?\s+)?(20\d{2}|19\d{2}|present|current)\b",
            re.IGNORECASE,
        )
        for match in date_pattern.finditer(text):
            ms, me = match.span()
            if any(not (me <= us or ms >= ue) for us, ue in used_spans):
                continue
            m1, y1, m2, y2 = match.groups()
            start_y = self._to_year_float(y1, m1, None)
            if y2.lower() in ["present", "current"]:
                end_y = current_year
            else:
                end_y = self._to_year_float(y2, m2, None, is_end=True)
            if start_y > current_year:
                continue
            end_y = min(end_y, current_year)
            if end_y >= start_y and (end_y - start_y) <= 35:
                intervals.append((start_y, end_y))

        # Pattern 3: Explicit mentions like "3+ years of experience"
        exp_mention = re.findall(
            r"\b(\d{1,2})\+?\s*(?:years?|yrs?)(?:\s+of)?\s+(?:work\s+|relevant\s+|industry\s+|professional\s+)?experience\b",
            text,
            re.IGNORECASE,
        )
        explicit_years = [float(y) for y in exp_mention if 1 <= float(y) <= 40]

        if intervals:
            merged = merge_intervals(intervals)
            calculated_duration = total_duration(merged)
            final_years = max(calculated_duration, max(explicit_years)) if explicit_years else calculated_duration
            return round(final_years, 1), merged

        if explicit_years:
            return round(max(explicit_years), 1), []

        return 0.0, []

    def detect_education(self, text: str) -> Dict[str, Any]:
        """Detect highest degree level, fields of study, and institutions."""
        text_low = text.lower()
        highest_rank = 0
        detected_degree = "None"

        for term, rank in DEGREE_RANKS.items():
            pattern = r"\b" + re.escape(term) + r"\b"
            if re.search(pattern, text_low):
                if rank > highest_rank:
                    highest_rank = rank
                    # Map to canonical degree name
                    if rank == 4:
                        detected_degree = "PhD"
                    elif rank == 3:
                        detected_degree = "Master"
                    elif rank == 2:
                        detected_degree = "Bachelor"
                    elif rank == 1:
                        detected_degree = "Diploma"

        # Detect majors / fields
        fields = []
        field_keywords = ["computer science", "software engineering", "data science", "information technology", "bioinformatics", "electrical engineering", "cybersecurity"]
        for fk in field_keywords:
            if fk in text_low:
                fields.append(fk.title())

        return {
            "degree": detected_degree,
            "rank": highest_rank,
            "fields": fields,
        }

    def extract_contact_and_links(self, text: str, sections: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Extract email, phone, GitHub/LinkedIn links, location hint, headline, and summary excerpt."""
        email_m = re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", text)
        phone_m = re.search(
            r"(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|\d{5}[\s.-]?\d{5})",
            text,
        )
        github_m = re.search(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9_.-]+", text, re.IGNORECASE)
        linkedin_m = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9_.-]+", text, re.IGNORECASE)

        def _norm_url(raw: Optional[str]) -> str:
            if not raw:
                return ""
            val = raw.strip().rstrip(".,;)")
            return val if val.lower().startswith("http") else f"https://{val}"

        summary_text = ((sections or {}).get("summary") or "").strip()
        summary_lines = [ln.strip() for ln in summary_text.splitlines() if ln.strip() and "@" not in ln]
        bio = " ".join(summary_lines)[:600]

        location_hint = ""
        loc_m = re.search(
            r"\b(Pune|Mumbai|Bengaluru|Bangalore|Hyderabad|Delhi|New Delhi|Noida|Gurugram|Gurgaon|"
            r"Chennai|Kolkata|Ahmedabad|Jaipur|Remote|India|London|Berlin|San Francisco|New York)\b",
            text,
            re.IGNORECASE,
        )
        if loc_m:
            location_hint = loc_m.group(1)

        headline = ""
        role_m = re.search(
            r"\b((?:Senior|Junior|Associate|Graduate|Full[\s-]?Stack|Backend|Frontend|Data|Cloud|DevOps|"
            r"Machine Learning|ML|AI|Cyber[\s-]?Security|Software|QA)\s+"
            r"(?:Developer|Engineer|Analyst|Scientist|Architect|Tester|Intern|Associate))\b",
            text,
            re.IGNORECASE,
        )
        if role_m:
            headline = re.sub(r"\s+", " ", role_m.group(1)).strip().title()

        return {
            "email": email_m.group(0) if email_m else "",
            "phone": phone_m.group(0).strip() if phone_m else "",
            "github": _norm_url(github_m.group(0)) if github_m else "",
            "linkedin": _norm_url(linkedin_m.group(0)) if linkedin_m else "",
            "location": location_hint,
            "headline": headline,
            "bio": bio,
        }

    def parse_resume(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        """Parse raw resume file into structured sections, skills, experience, education, and contact info."""
        raw_text = self.extract_text(file_bytes, filename)
        sections = self.segment_sections(raw_text)

        exact_skills = self._extract_exact_skills(raw_text)
        skills = self.extract_skills(raw_text)
        is_valid_resume, invalid_reason, validation_details = self.validate_is_resume(
            raw_text, sections, filename, exact_skills=exact_skills
        )
        # NEVER fall back to raw_text for experience date ranges (avoids parsing EDUCATION years like "2024–2028").
        if sections["experience"].strip():
            exp_years, intervals = self.parse_experience_years(sections["experience"])
        else:
            # Only check explicit "X years of experience" mentions in summary when no experience section exists.
            explicit_hits = re.findall(
                r"\b(\d{1,2})\+?\s*(?:years?|yrs?)(?:\s+of)?\s+(?:work\s+|relevant\s+|industry\s+|professional\s+)?experience\b",
                sections["summary"],
                re.IGNORECASE,
            )
            valid_explicit = [float(y) for y in explicit_hits if 1 <= float(y) <= 40]
            exp_years = round(max(valid_explicit), 1) if valid_explicit else 0.0
            intervals = []
        education = self.detect_education(sections["education"] or raw_text)
        contact = self.extract_contact_and_links(raw_text, sections)

        # Extract name heuristic (first line or first non-empty string in summary)
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        candidate_name = lines[0] if lines and len(lines[0]) <= 50 else "Candidate"

        # Enrich with Zoho Catalyst Zia Text Analytics (NER + Keywords) when running on Catalyst
        zia_insights = None
        if is_valid_resume:
            try:
                from backend.app.services.catalyst_zia import analyze_resume_with_zia
                zia_insights = analyze_resume_with_zia(raw_text)
                if zia_insights and candidate_name == "Candidate" and zia_insights.get("persons"):
                    candidate_name = zia_insights["persons"][0]
            except Exception:
                zia_insights = None

        return {
            "candidate_name": candidate_name,
            "raw_text": raw_text,
            "sections": sections,
            "skills": skills,
            "exact_skills": exact_skills,
            "is_valid_resume": is_valid_resume,
            "invalid_resume_reason": invalid_reason,
            "validation_details": validation_details,
            "experience_years": exp_years,
            "experience_intervals": intervals,
            "education": education,
            "contact": contact,
            "zia_insights": zia_insights,
        }

    def calculate_fit(self, parsed_resume: Dict[str, Any], job_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Compute deterministic fit score and screening status per Section 5.2."""
        required_skills = job_dict.get("required_skills", [])
        preferred_skills = job_dict.get("preferred_skills", [])
        min_exp = job_dict.get("min_experience_years", 0)
        required_edu_levels = job_dict.get("education_levels", ["Bachelor"])
        pass_threshold = job_dict.get("pass_threshold", 0.65)
        skill_weights = job_dict.get("skill_weights", {})

        raw_text = (parsed_resume.get("raw_text") or "").strip()
        is_valid_doc = parsed_resume.get("is_valid_resume", True)
        if not is_valid_doc or (parsed_resume.get("raw_text") is not None and not raw_text):
            reason = parsed_resume.get("invalid_resume_reason") or "Uploaded document is not a valid resume."
            return {
                "fit_score": 0.0,
                "status": "REJECTED",
                "pass_threshold": pass_threshold,
                "ml_probability": 0.0,
                "category_scores": {
                    "skills": 0.0,
                    "experience": 0.0,
                    "education": 0.0,
                },
                "matched_required_skills": [],
                "missing_required_skills": list(required_skills),
                "matched_preferred_skills": [],
                "reasons": [reason],
            }

        candidate_skills = set(parsed_resume.get("skills", []))
        candidate_exp = parsed_resume.get("experience_years", 0.0)
        candidate_edu = parsed_resume.get("education", {})
        cand_edu_rank = candidate_edu.get("rank", 0)

        from backend.app.services.skill_matcher import skill_matches

        # 1. Skill Score (supports multi-word phrases, synonyms, and strict word boundaries)
        matched_required = [s for s in required_skills if skill_matches(candidate_skills, s)]
        missing_required = [s for s in required_skills if s not in matched_required]
        matched_preferred = [s for s in preferred_skills if skill_matches(candidate_skills, s)]
        total_matched_skills = len(matched_required) + len(matched_preferred)

        # Calculate weighted required coverage
        if skill_weights and any(s in skill_weights for s in required_skills):
            total_req_w = sum(skill_weights.get(s, 1.0) for s in required_skills)
            req_score = sum(skill_weights.get(s, 1.0) for s in matched_required) / max(total_req_w, 0.001)
        else:
            req_score = len(matched_required) / max(len(required_skills), 1)

        if total_matched_skills == 0:
            skill_score = 0.0
        else:
            pref_score = len(matched_preferred) / max(len(preferred_skills), 1) if preferred_skills else 0.0
            skill_score = min(1.0, (0.80 * req_score + 0.20 * pref_score) if preferred_skills else req_score)

        # 2. Experience Score (do not award free experience points when zero role skills matched)
        if min_exp == 0:
            exp_score = 1.0 if total_matched_skills > 0 else 0.0
        else:
            ratio = candidate_exp / float(min_exp)
            if ratio >= 1.0:
                exp_score = 1.0
            else:
                # Smooth penalty curve
                exp_score = max(0.0, ratio ** 1.2)

        # 3. Education Score (zero when no education credentials detected)
        req_ranks = [DEGREE_RANKS.get(e.lower(), 2) for e in required_edu_levels]
        min_req_rank = min(req_ranks) if req_ranks else 2
        if cand_edu_rank <= 0:
            edu_score = 0.0
        elif cand_edu_rank >= min_req_rank:
            edu_score = 1.0
        elif cand_edu_rank == min_req_rank - 1:
            edu_score = 0.6
        else:
            edu_score = 0.2

        # Combined deterministic fit: 55% skill + 25% experience + 20% education
        deterministic_fit = round(0.55 * skill_score + 0.25 * exp_score + 0.20 * edu_score, 3)

        # Rejection reasons
        reasons = []
        if missing_required:
            reasons.append(f"Missing required skills: {', '.join(missing_required)}")
        if candidate_exp < min_exp:
            reasons.append(f"Experience deficit: {candidate_exp} years vs {min_exp} years required")
        if cand_edu_rank < min_req_rank:
            reasons.append(f"Education level below requirement ({candidate_edu.get('degree')} vs {', '.join(required_edu_levels)})")

        status = "PASSED" if (deterministic_fit >= pass_threshold and not missing_required) else "REJECTED"

        # ML Model screening prediction (with deterministic fallback; never award nonzero prob on zero fit)
        ml_probability = deterministic_fit
        model = self.get_screening_model()
        if model is not None and deterministic_fit > 0.0 and total_matched_skills > 0:
            try:
                features = [
                    skill_score,
                    exp_score,
                    edu_score,
                    deterministic_fit,
                    len(matched_required),
                    len(missing_required),
                ]
                ml_prob = model.predict_proba([features])[0][1]
                ml_probability = round(float(ml_prob), 3)
            except Exception as e:
                logger.debug("Screening model inference fallback to deterministic fit: %s", e)

        return {
            "fit_score": deterministic_fit,
            "status": status,
            "pass_threshold": pass_threshold,
            "ml_probability": ml_probability,
            "category_scores": {
                "skills": round(skill_score, 3),
                "experience": round(exp_score, 3),
                "education": round(edu_score, 3),
            },
            "matched_required_skills": matched_required,
            "missing_required_skills": missing_required,
            "matched_preferred_skills": matched_preferred,
            "reasons": reasons,
        }


# Global singleton instance
resume_service = ResumeService()
