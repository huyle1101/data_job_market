"""
gemini_job_extractor.py
========================
Reusable, importable Gemini-based job-posting extraction pipeline.

Pipeline (unchanged from the original script):
    Step 1 - Relevance check   (cheap, large batches)  -> is_data_relevant
    Step 2 - Full extraction   (heavy, smaller batches) -> all warehouse columns

What changed vs. the old `api_gemini_extract.py`:
    1. Schema rewritten to match the target DWH table (see ALL_OUTPUT_FIELDS).
    2. skill_category / skill_group now follow the fixed enum taxonomy and are
       returned as PARALLEL ARRAYS aligned with raw_skills (index i in raw_skills
       <-> skill_category[i] <-> skill_group[i]) so the table can be unnested later.
    3. company_name / raw_skills / raw_industries go through an EntityNormalizer
       that guarantees a single canonical spelling per real-world entity across
       the WHOLE dataset (not just within one batch).
    4. Fields that already exist in the raw data are VERIFIED, enriched, and
       translated to English by Gemini; purely technical/identifier fields
       (ids, urls, timestamps) are handled by code only and never sent to Gemini.
    5. Batch / catch-up (resume) / retry / key+model rotation logic preserved as-is.
    6. Refactored into a class (`GeminiJobExtractor`) so it can be imported and
       reused across multiple source platforms instead of being a standalone script.

Usage from another file:
    from gemini_job_extractor import GeminiJobExtractor

    extractor = GeminiJobExtractor.from_env(platform="careerviet")
    df = extractor.run(
        input_json="raw_data/careerviet_20260523.json",
        output_csv="processed_data/careerviet_20260523.csv",
    )
"""

import os
import re
import json
import time
import difflib
import unicodedata
from datetime import datetime, timezone
from typing import Optional

import pandas as pd
from google import genai
from google.genai import types
from dotenv import load_dotenv


# =============================================================================
# 1. SKILL TAXONOMY  (fixed enum, see skill_category / skill_group image)
# =============================================================================

# category -> group  (single source of truth; skill_group is DERIVED from this,
# never asked from Gemini directly, so category/group can never disagree)
SKILL_CATEGORY_TO_GROUP: dict[str, str] = {
    # --- Core Data Technical ---
    "Programming Language":               "Core Data Technical",
    "Database & Storage":                 "Core Data Technical",
    "Data Integration & Orchestration":   "Core Data Technical",
    "BI And Visualization":               "Core Data Technical",
    "Data Storytelling":                  "Core Data Technical",
    # --- Advanced Analytics & Infrastructure ---
    "Machine Learning, AI & Data Science": "Advanced Analytics & Infrastructure",
    "Mathematics & Statistics":            "Advanced Analytics & Infrastructure",
    "Software Engineering Principles":     "Advanced Analytics & Infrastructure",
    "Cloud Platform":                      "Advanced Analytics & Infrastructure",
    "DevOps & SysAdmin":                   "Advanced Analytics & Infrastructure",
    # --- Business & Governance ---
    "Data Governance & Management":        "Business & Governance",
    "Domain Knowledge":                    "Business & Governance",
    # --- Human Skills ---
    "Soft Skill":                          "Human Skills",
    "Foreign Language":                    "Human Skills",
    # --- Others ---
    "Uncategorized / Others":              "Others",
}
SKILL_CATEGORY_ENUM: list[str] = list(SKILL_CATEGORY_TO_GROUP.keys())
SKILL_GROUP_ENUM: list[str] = [
    "Core Data Technical", "Advanced Analytics & Infrastructure",
    "Business & Governance", "Human Skills", "Others",
]


# =============================================================================
# 2. OUTPUT SCHEMA  (matches the target warehouse table)
# =============================================================================

# Fields handled ENTIRELY by code — never sent to Gemini.
# These are identifiers/urls/timestamps; there is nothing for an LLM to
# "enrich" or "translate" about them, so we don't waste tokens on them.
CODE_ONLY_FIELDS: list[str] = [
    "extracted_at", "platform", "external_id", "job_url", "company_logo_url",
]

# Fields that may already exist in raw data -> Gemini VERIFIES them, fixes them
# if wrong, and standardizes/translates them to English.
VERIFY_FROM_RAW: list[str] = [
    "title", "company_name", "employment_type", "seniority_level",
    "raw_posted_date", "raw_due_date", "city_name",
]

# Fields Gemini must always extract fresh from the free text.
EXTRACT_ONLY: list[str] = [
    "is_data_relevant",
    "job_description", "benefits",
    "education_level", "work_type", "region",
    "raw_min_salary", "raw_max_salary", "raw_is_salary_negotiable",
    "raw_min_experience", "raw_max_experience",
    "raw_industries", "raw_skills", "skill_category",
    # NOTE: skill_group is NOT requested from Gemini — it is derived in code
    # from skill_category via SKILL_CATEGORY_TO_GROUP, see process_batch().
]

# Everything that is asked from / returned by Gemini (skill_group included as a
# placeholder key so the empty/fallback template always has the column).
GEMINI_FIELDS: list[str] = VERIFY_FROM_RAW + EXTRACT_ONLY + ["skill_group"]

# Final column order for the output CSV / DataFrame.
ALL_OUTPUT_FIELDS: list[str] = [
    "is_data_relevant", "is_job_relevant",
    "extracted_at", "platform", "external_id", "job_url",
    "title", "job_description", "benefits",
    "employment_type", "seniority_level", "education_level", "work_type",
    "raw_posted_date", "raw_due_date",
    "raw_min_salary", "raw_max_salary", "raw_is_salary_negotiable",
    "raw_min_experience", "raw_max_experience",
    "city_name", "region", "company_name", "company_logo_url",
    "raw_industries", "raw_skills", "skill_category", "skill_group",
    "error_log",
]

# Default mapping: output_column -> raw_column_name in the source JSON.
# Override per-platform via `raw_field_map=` if a source uses different names.
DEFAULT_RAW_FIELD_MAP: dict[str, str] = {
    # CODE_ONLY fields -> raw column to copy from
    "external_id":       "id",
    "job_url":           "url",
    "company_logo_url":  "company_logo_url",
    # VERIFY_FROM_RAW fields -> raw column to fall back to if not already filled
    "title":             "title",
    "company_name":      "company_name",
    "employment_type":   "employment_type",
    "seniority_level":   "position",
    "raw_posted_date":   "posted_date",
    "raw_due_date":      "due_date",
    "city_name":         "location",
    # raw-only inputs (no matching output column) used just to build the prompt
    "job_category":      "job_category",
    "salary":            "salary",
    "experience":        "experience",
    "location":          "location",
    "benefits":          "benefits",
    "job_description":   "job_requirements",
    "other_information": "other_information",
}

# Ready-made raw_field_map for Facebook group posts (post_id, job_post_detail,
# posted_at, comments — everything else is embedded as free text inside
# job_post_detail, so most DEFAULT_RAW_FIELD_MAP columns just won't exist and
# will harmlessly resolve to empty). Pass this as `raw_field_map=FACEBOOK_RAW_FIELD_MAP`.
FACEBOOK_RAW_FIELD_MAP: dict[str, str] = {
    "external_id":       "post_id",        # e.g. "groups/datajob/permalink/.../"
    "job_description":   "job_post_detail",# the whole free-text post
    "raw_posted_date":   "posted_at",
    "other_information": "comments",       # list[str] of comments, extra context
}


# =============================================================================
# 3. ENTITY NORMALIZER
#    Guarantees ONE canonical spelling per real-world company / skill / industry
#    across the ENTIRE dataset (point 3 of the spec), not just within one batch.
# =============================================================================

class EntityNormalizer:
    """
    Maintains a persisted alias map per namespace ("company_name", "skill",
    "industry"). Every new value is matched (exact, then fuzzy) against values
    already seen; if it's a near-duplicate of something already canonicalized,
    the EXISTING canonical string is reused instead of creating a new variant.
    """

    def __init__(self, alias_path: Optional[str] = None):
        self.alias_path = alias_path
        self.canon: dict[str, dict[str, str]] = {"company_name": {}, "skill": {}, "industry": {}}
        self._load()

    def _load(self):
        if self.alias_path and os.path.exists(self.alias_path):
            try:
                with open(self.alias_path, "r", encoding="utf-8") as f:
                    self.canon = json.load(f)
            except (json.JSONDecodeError, OSError):
                pass  # start fresh if the file is corrupted/unreadable

    def save(self):
        if not self.alias_path:
            return
        os.makedirs(os.path.dirname(self.alias_path) or ".", exist_ok=True)
        with open(self.alias_path, "w", encoding="utf-8") as f:
            json.dump(self.canon, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _key(value: str) -> str:
        """Lowercase, strip accents/punctuation/legal suffixes -> comparable key."""
        if not value:
            return ""
        s = value.replace("đ", "d").replace("Đ", "D")  # NFKD does NOT decompose đ/Đ
        s = unicodedata.normalize("NFKD", s)
        s = "".join(c for c in s if not unicodedata.combining(c))
        s = s.lower().strip()
        s = re.sub(r"[^\w\s]", " ", s)
        s = re.sub(
            r"\b(jsc|co|ltd|llc|corp|corporation|company|inc|group|joint stock company)\b",
            "", s,
        )
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def resolve(self, namespace: str, value: str, threshold: float = 0.90) -> str:
        """Return the canonical display string for `value` within `namespace`."""
        if not value or not str(value).strip():
            return value
        value = str(value).strip()
        key = self._key(value)
        if not key:
            return value

        bucket = self.canon.setdefault(namespace, {})
        if key in bucket:
            return bucket[key]

        # Fuzzy match against everything seen so far in this namespace.
        best_key, best_score = None, 0.0
        for existing_key in bucket:
            score = difflib.SequenceMatcher(None, key, existing_key).ratio()
            if score > best_score:
                best_key, best_score = existing_key, score

        if best_key and best_score >= threshold:
            canonical = bucket[best_key]
            bucket[key] = canonical  # remember this spelling too, so next time it's instant
            return canonical

        # Genuinely new entity — it becomes its own canonical form.
        bucket[key] = value
        return value


# =============================================================================
# 3b. CITY_NAME ENUM
#     Vietnam's 34 provinces/cities after the 2025 administrative merger
#     (Resolution 202/2025/QH15, effective 1 July 2025 — replaces the old 63).
#     city_name is a CLOSED set: it must always be one of these 34 values.
# =============================================================================

CITY_NAME_ENUM: list[str] = [
    "Hanoi", "Hue", "Lai Chau", "Dien Bien", "Son La", "Lang Son", "Quang Ninh",
    "Thanh Hoa", "Nghe An", "Ha Tinh", "Cao Bang",
    "Tuyen Quang", "Lao Cai", "Thai Nguyen", "Phu Tho", "Bac Ninh", "Hung Yen",
    "Hai Phong", "Ninh Binh", "Quang Tri", "Da Nang", "Quang Ngai", "Gia Lai",
    "Khanh Hoa", "Lam Dong", "Dak Lak",
    "Ho Chi Minh City", "Dong Nai", "Tay Ninh", "Can Tho", "Vinh Long",
    "Dong Thap", "Ca Mau", "An Giang",
]

# Old (pre-2025-merger) province names AND well-known major cities/districts that
# now fall under a different province -> the correct new province from the enum
# above. This is a SAFETY NET so city_name always resolves correctly even if the
# raw text or the model still uses the old name. Keys are matched after the same
# accent-stripping / lowercasing normalization as EntityNormalizer._key.
CITY_NAME_ALIASES: dict[str, str] = {
    # --- old provinces absorbed into a new province (now closed, won't grow) ---
    "ba ria vung tau": "Ho Chi Minh City", "binh duong": "Ho Chi Minh City",
    "binh phuoc": "Dong Nai",
    "long an": "Tay Ninh",
    "soc trang": "Can Tho", "hau giang": "Can Tho",
    "ben tre": "Vinh Long", "tra vinh": "Vinh Long",
    "tien giang": "Dong Thap",
    "bac lieu": "Ca Mau",
    "kien giang": "An Giang",
    "ha giang": "Tuyen Quang",
    "yen bai": "Lao Cai",
    "bac kan": "Thai Nguyen",
    "vinh phuc": "Phu Tho", "hoa binh": "Phu Tho",
    "bac giang": "Bac Ninh",
    "thai binh": "Hung Yen",
    "hai duong": "Hai Phong",
    "ha nam": "Ninh Binh", "nam dinh": "Ninh Binh",
    "quang binh": "Quang Tri",
    "quang nam": "Da Nang",
    "kon tum": "Quang Ngai",
    "binh dinh": "Gia Lai",
    "ninh thuan": "Khanh Hoa",
    "dak nong": "Lam Dong", "binh thuan": "Lam Dong",
    "phu yen": "Dak Lak",
    # --- common major cities/districts often used in raw job postings ---
    "ho chi minh": "Ho Chi Minh City", "tp hcm": "Ho Chi Minh City",
    "tphcm": "Ho Chi Minh City", "sai gon": "Ho Chi Minh City",
    "vung tau": "Ho Chi Minh City", "thu dau mot": "Ho Chi Minh City",
    "thu duc": "Ho Chi Minh City", "di an": "Ho Chi Minh City",
    "bien hoa": "Dong Nai",
    "tan an": "Tay Ninh",
    "rach gia": "An Giang", "long xuyen": "An Giang", "phu quoc": "An Giang",
    "my tho": "Dong Thap",
    "buon ma thuot": "Dak Lak", "tuy hoa": "Dak Lak",
    "da lat": "Lam Dong", "phan thiet": "Lam Dong", "bao loc": "Lam Dong",
    "nha trang": "Khanh Hoa", "cam ranh": "Khanh Hoa",
    "quy nhon": "Gia Lai", "pleiku": "Gia Lai",
    "tam ky": "Da Nang", "hoi an": "Da Nang",
    "dong hoi": "Quang Tri", "dong ha": "Quang Tri",
    "nam dinh city": "Ninh Binh", "phu ly": "Ninh Binh",
    "ha long": "Quang Ninh", "cam pha": "Quang Ninh", "mong cai": "Quang Ninh",
    "vinh city": "Nghe An",
    "sam son": "Thanh Hoa",
    "moc chau": "Son La",
    "dien bien phu": "Dien Bien",
    "viet tri": "Phu Tho",
    "sa pa": "Lao Cai",
    "ha noi": "Hanoi",
}

# Pre-computed lookup tables (built once at import time).
_CITY_ENUM_LOOKUP: dict[str, str] = {EntityNormalizer._key(c): c for c in CITY_NAME_ENUM}
_CITY_ALIAS_LOOKUP: dict[str, str] = {EntityNormalizer._key(k): v for k, v in CITY_NAME_ALIASES.items()}


def resolve_city_name(raw_value) -> Optional[str]:
    """
    Force any city_name value into the closed 34-province enum above.
    Order: exact enum match -> known alias (old province / major city) ->
    fuzzy match against the 34 canonical names -> None if nothing is close enough.
    """
    if not raw_value or not str(raw_value).strip():
        return None
    key = EntityNormalizer._key(str(raw_value))
    if not key:
        return None
    if key in _CITY_ENUM_LOOKUP:
        return _CITY_ENUM_LOOKUP[key]
    if key in _CITY_ALIAS_LOOKUP:
        return _CITY_ALIAS_LOOKUP[key]
    # Fuzzy fallback against the 34 canonical names only (closed set, safe to fuzzy match).
    best_city, best_score = None, 0.0
    for enum_key, enum_name in _CITY_ENUM_LOOKUP.items():
        score = difflib.SequenceMatcher(None, key, enum_key).ratio()
        if score > best_score:
            best_city, best_score = enum_name, score
    return best_city if best_score >= 0.6 else None


# =============================================================================
# 4. MAIN EXTRACTOR
# =============================================================================

class GeminiJobExtractor:
    def __init__(
        self,
        api_keys: list[str],
        model_list: list[str],
        platform: str,
        raw_field_map: Optional[dict[str, str]] = None,
        batch_size: int = 10,
        relevance_batch_size: int = 20,
        max_retries: int = 5,
        normalize_entities: bool = True,
        alias_store_path: Optional[str] = None,
        request_delay: float = 2.0,
        check_job_relevance: bool = False,
        base_url: Optional[str] = None,
    ):
        self.api_keys = [k for k in api_keys if k]
        if not self.api_keys:
            raise ValueError("No valid Gemini API key provided.")
        self.model_list = [m for m in model_list if m]
        if not self.model_list:
            raise ValueError("No valid Gemini model provided.")

        self.platform = platform
        self.raw_field_map = {**DEFAULT_RAW_FIELD_MAP, **(raw_field_map or {})}
        self.batch_size = batch_size
        self.relevance_batch_size = relevance_batch_size
        self.max_retries = max_retries
        self.request_delay = request_delay

        self._key_idx = 0
        self._model_idx = 0
        self.client = genai.Client(api_key=self.api_keys[self._key_idx])
        self.config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )

        self.normalize_entities = normalize_entities
        self.normalizer = EntityNormalizer(alias_store_path) if normalize_entities else None

        # check_job_relevance: for noisy sources like Facebook groups, where many
        # posts are NOT actual job postings (questions, event ads, discussions).
        # base_url: optional prefix to build job_url when raw data only has a
        # relative id/path (e.g. Facebook's post_id), see run()'s passthrough step.
        self.check_job_relevance = check_job_relevance
        self.base_url = base_url

        print(f"🔑 {len(self.api_keys)} API key(s) | 🧠 {len(self.model_list)} model(s): {self.model_list}")

    # -------------------------------------------------------------------
    # Convenience constructor matching the old .env naming convention
    # (API_KEY_01..06, MODEL_01..05)
    # -------------------------------------------------------------------
    @classmethod
    def from_env(cls, platform: str, **kwargs) -> "GeminiJobExtractor":
        api_keys, model_list = load_keys_and_models_from_env()
        return cls(api_keys=api_keys, model_list=model_list, platform=platform, **kwargs)

    # -------------------------------------------------------------------
    # Key / model rotation (unchanged logic)
    # -------------------------------------------------------------------
    def _switch_api_key(self):
        self._key_idx = (self._key_idx + 1) % len(self.api_keys)
        self.client = genai.Client(api_key=self.api_keys[self._key_idx])
        print(f"    🔄 Rotated to API Key #{self._key_idx + 1}")

    def _rotate_model(self) -> bool:
        """Rotate to next model. Returns False if a full cycle was completed."""
        next_idx = (self._model_idx + 1) % len(self.model_list)
        if next_idx == 0:
            self._model_idx = 0
            return False
        self._model_idx = next_idx
        return True

    def _model_label(self) -> str:
        return f"{self.model_list[self._model_idx]} [{self._model_idx + 1}/{len(self.model_list)}]"

    # -------------------------------------------------------------------
    # Small helpers
    # -------------------------------------------------------------------
    @staticmethod
    def _has_value(val) -> bool:
        if val is None:
            return False
        try:
            if pd.isna(val):
                return False
        except (TypeError, ValueError):
            pass
        return str(val).strip() not in ("", "[]")

    def _pick(self, row: pd.Series, output_col: str, default=""):
        """Prefer an already-populated OUTPUT column; else fall back to its RAW source column."""
        val = row.get(output_col)
        if self._has_value(val):
            return val
        raw_col = self.raw_field_map.get(output_col, output_col)
        val = row.get(raw_col, default)
        return val if self._has_value(val) else default

    # -------------------------------------------------------------------
    # STEP 1 — Relevance check
    # -------------------------------------------------------------------
    def _build_relevance_prompt(self, profiles: list[dict]) -> str:
        blocks = []
        for i, p in enumerate(profiles):
            blocks.append(
                f"=== PROFILE_{i} ===\n"
                f"Title: {p.get('title', '')}\n"
                f"Job Category: {p.get('job_category', '')}\n"
                f"Seniority Level: {p.get('seniority_level', '')}\n"
                f"Description (first 500 chars): {str(p.get('job_description', ''))[:500]}"
            )

        job_relevance_key = ""
        job_relevance_rules = ""
        if self.check_job_relevance:
            job_relevance_key = "- is_job_relevant (boolean)\n"
            job_relevance_rules = """
is_job_relevant: true ONLY if this post is an ACTUAL recruitment post — a company
or recruiter directly announcing one or more specific open position(s) they are
hiring for (job title, requirements, how to apply, etc.).
FALSE for: questions/discussions about interview experience, asking for advice or
opinions, course/webinar/scholarship/exchange-program promotions, comment-style
chit-chat, someone asking to be referred, or anything that is not a direct hiring
announcement. When in doubt, lean FALSE.
"""

        return f"""You are classifying job postings.
Below are {len(profiles)} job postings separated by "=== PROFILE_N ===".

For EACH profile, decide if the role's PRIMARY function is data-focused.
Return EXACTLY ONE JSON array of {len(profiles)} objects, each with these keys:
{job_relevance_key}- is_data_relevant (boolean)
{job_relevance_rules}
is_data_relevant — TRUE: Data Engineer, Data Analyst, Data Scientist, BI Developer,
      ETL Developer, Analytics Engineer, ML Engineer, Database Administrator, Data
      Architect, Data Warehouse, Business Intelligence, AI/ML roles with heavy data
      work.
is_data_relevant — FALSE: Backend Developer, Frontend Developer, DevOps, QA,
       Marketing, Sales, Product Manager, HR, Finance — even if they occasionally
       use data tools.
When in doubt, lean FALSE.

Rules:
- Return raw JSON array only, no markdown.
- Order must match PROFILE_0, PROFILE_1, etc.

{''.join(chr(10) + b for b in blocks)}
"""

    def check_relevance_batch(self, profiles: list[dict]) -> list[dict]:
        """Step 1: ask Gemini for is_data_relevant (and is_job_relevant if enabled).
        Falls back to all-True on error (same fail-open behavior as before)."""
        fallback = [{"is_data_relevant": True, "is_job_relevant": True} for _ in profiles]
        prompt = self._build_relevance_prompt(profiles)
        attempt = 0
        while attempt < self.max_retries:
            try:
                model = self.model_list[self._model_idx]
                response = self.client.models.generate_content(
                    model=model, contents=prompt, config=self.config,
                )
                raw = response.text.strip()
                match = re.search(r"\[.*\]", raw, re.DOTALL)
                if not match:
                    raise ValueError("No JSON array in relevance response.")
                parsed = json.loads(match.group())
                if len(parsed) != len(profiles):
                    raise ValueError(f"Expected {len(profiles)} items, got {len(parsed)}")
                return [
                    {
                        "is_data_relevant": bool(item.get("is_data_relevant", True)),
                        "is_job_relevant": (
                            bool(item.get("is_job_relevant", True))
                            if self.check_job_relevance else True
                        ),
                    }
                    for item in parsed
                ]

            except Exception as e:
                err = str(e)
                is_quota = "429" in err or "RESOURCE_EXHAUSTED" in err
                is_5xx = "500" in err or "503" in err or "INTERNAL" in err or "UNAVAILABLE" in err

                if is_quota:
                    print("    ⚠️ Relevance check — 429, rotating key...")
                    self._switch_api_key()
                    time.sleep(2)
                elif is_5xx:
                    rotated = self._rotate_model()
                    if rotated:
                        print(f"    🔄 Relevance check — 503, rotated to: {self._model_label()}")
                    else:
                        wait_time = 5 * (2 ** attempt)
                        print(f"    ⚠️ Relevance check — full model cycle, waiting {wait_time}s...")
                        time.sleep(wait_time)
                        attempt += 1
                else:
                    print(f"    ⚠️ Relevance check failed: {err[:100]} — defaulting all to True")
                    return fallback

        print("    ⚠️ Relevance check max retries — defaulting all to True")
        return fallback

    # -------------------------------------------------------------------
    # STEP 2 — Full extraction
    # -------------------------------------------------------------------
    def _build_batch_prompt(self, profiles: list[dict]) -> str:
        category_lines = "\n".join(
            f'  - "{cat}"  -> group: "{grp}"' for cat, grp in SKILL_CATEGORY_TO_GROUP.items()
        )
        city_enum_lines = ", ".join(f'"{c}"' for c in CITY_NAME_ENUM)

        blocks = []
        for i, p in enumerate(profiles):
            pre_filled_section = ""
            if p.get("pre_filled"):
                lines = "\n        ".join(f"{k}: {v}" for k, v in p["pre_filled"].items())
                pre_filled_section = (
                    "\n        --- PRE-FILLED (verify, enrich, translate to English) ---\n"
                    f"        {lines}"
                )

            raw_text = f"""
        Title: {p.get('title', '')}
        Job Category (raw hint): {p.get('job_category', '')}
        Employment Type: {p.get('employment_type', '')}
        Seniority Level: {p.get('seniority_level', '')}
        Salary Text: {p.get('salary', '')}
        Experience Text: {p.get('experience', '')}
        Location Text: {p.get('location', '')}
        Benefits Text: {p.get('benefits', '')}
        Other Info: {p.get('other_information', '')}
        Posted Date: {p.get('raw_posted_date', '')}
        Due Date: {p.get('raw_due_date', '')}
        Requirements & Description: {p.get('job_description', '')}
        {pre_filled_section}
        """
            blocks.append(f"=== PROFILE_{i} ===\n{raw_text.strip()}")

        prompt = f"""You are a Data Engineer populating a job-postings Data Warehouse.
Below are {len(profiles)} raw job postings separated by "=== PROFILE_N ===".

Some fields are marked "PRE-FILLED (verify, enrich, translate to English)":
- If the value is correct for that column, KEEP it, but still translate/standardize it
  into English if it isn't already.
- If it is wrong, vague, or in Vietnamese, REPLACE it with the corrected, English,
  standardized value.
- For all other fields below: extract from the raw text.

Return EXACTLY ONE JSON array of {len(profiles)} objects. Each object MUST have these keys:

- is_data_relevant (boolean): true only if the role's PRIMARY function is data-focused
  (Data Engineer, Data Analyst, Data Scientist, BI Developer, ETL Developer, Analytics
  Engineer, ML Engineer, DBA, Data Architect, Data Warehouse, BI, AI/ML with heavy data
  work). False for Backend/Frontend/DevOps/QA/Marketing/Sales/PM/HR/Finance, etc.
  When in doubt, lean FALSE.

- title (string or null): job title. KEEP the original language — do not translate the
  title itself, just clean up casing/typos.
- job_description (string or null): a clean, concise version of the requirements &
  description text. KEEP the original language — do not translate.
- benefits (string or null): a clean version of the benefits text. KEEP the original
  language — do not translate.

- employment_type (string or null): standardized to ENGLISH, one of:
  "Full-time", "Part-time", "Contract", "Internship", "Freelance".
- seniority_level (string or null): standardized to ENGLISH, one of:
  "Intern", "Entry Level", "Junior", "Mid Level", "Senior", "Lead", "Manager",
  "Director", "Executive".
- education_level (string or null): standardized to ENGLISH, one of:
  "High School", "Associate Degree", "Bachelor's Degree", "Master's Degree",
  "Doctorate", "Not Required".
- work_type (string or null): standardized to ENGLISH, one of:
  "On-site", "Remote", "Hybrid". Infer from the text; default to "On-site" if unclear.

- raw_posted_date (string or null): the posting date as a clean string. Do not invent dates.
- raw_due_date (string or null): the application deadline as a clean string.

- raw_min_salary (string or null): minimum salary converted to VND, digits only as a
  string (e.g. "12000000"). Convert shorthand like "12 Tr" / "12tr" -> "12000000".
  If the figure cannot be meaningfully converted to VND, return the cleaned original text.
- raw_max_salary (string or null): maximum salary, same rule as raw_min_salary.
- raw_is_salary_negotiable (boolean): true if the salary text says "Cạnh tranh" /
  "Thỏa thuận" / "Negotiable".
- raw_min_experience (string or null): minimum years of experience required, digits only.
- raw_max_experience (string or null): maximum years of experience required, digits only.

- city_name (string or null): MUST be EXACTLY ONE of these 34 values (Vietnam's
  provinces/cities after the 2025 administrative merger — do NOT output anything
  outside this list, and do NOT invent abbreviations or variants):
  {city_enum_lines}
  If the raw text mentions an OLD (pre-2025) province, district, or city that no
  longer exists on its own (e.g. "Thủ Đức", "Biên Hòa", "Nha Trang", "Bình Dương",
  "Vũng Tàu"), map it to the new province/city it now belongs to (e.g. "Thủ Đức" /
  "Biên Hòa" / "Bình Dương" / "Vũng Tàu" -> the new "Ho Chi Minh City" or "Dong Nai"
  as appropriate; "Nha Trang" -> "Khanh Hoa"). If you truly cannot determine which
  of the 34 it is, return null.
- region (string or null): ENGLISH, one of "Northern Vietnam", "Central Vietnam",
  "Southern Vietnam", inferred from city_name.

- company_name (string or null): the OFFICIAL company name, cleaned of marketing fluff.
  CONSISTENCY RULE: if you already used a name for this same company earlier in this
  batch, reuse the EXACT same string — never invent a second variant (abbreviation,
  different casing, with/without legal suffix) for the same company.

- raw_industries (array of strings): standardized ENGLISH industry names this job/company
  belongs to (e.g. "Information Technology", "Banking & Finance", "E-commerce",
  "Manufacturing", "Retail"). CONSISTENCY RULE: use ONE canonical English term per
  real-world industry — never output two different strings for the same industry
  (e.g. never both "IT" and "Information Technology"; always the full standardized form).
  Return [] if none found.

- raw_skills (array of strings): ALL skills mentioned (technical tools/languages/
  frameworks, soft skills, certifications). Use the canonical, standardized English term
  for each skill (e.g. always "Python", never "python" / "Python Programming" /
  "Python3"). CONSISTENCY RULE: one canonical spelling per skill, no duplicates within
  the array. Return [] if none found.
- skill_category (array of strings, SAME LENGTH and SAME ORDER as raw_skills): for each
  skill in raw_skills, classify it into EXACTLY ONE of these categories:
{category_lines}
  Use "Uncategorized / Others" only if nothing else fits.

Rules:
- If data is missing for a field, use null (or [] for arrays).
- Do NOT output markdown blocks (no ```json), just the raw JSON array.
- The order of objects must match PROFILE_0, PROFILE_1, etc.

{''.join(chr(10) + b for b in blocks)}
"""
        return prompt

    def _normalize_result(self, result: dict) -> dict:
        """Apply the persistent EntityNormalizer to company_name / raw_skills / raw_industries."""
        if not self.normalizer:
            return result
        if result.get("company_name"):
            result["company_name"] = self.normalizer.resolve(
                "company_name", result["company_name"], threshold=0.88
            )
        if result.get("raw_skills"):
            result["raw_skills"] = [
                self.normalizer.resolve("skill", s, threshold=0.92) for s in result["raw_skills"]
            ]
        if result.get("raw_industries"):
            result["raw_industries"] = [
                self.normalizer.resolve("industry", s, threshold=0.90) for s in result["raw_industries"]
            ]
        return result

    def process_batch(self, profiles: list[dict]) -> list[dict]:
        """Calls Gemini with key + model rotation and error handling (unchanged retry logic)."""
        empty_result = lambda: {f: None for f in GEMINI_FIELDS}
        fallback = [empty_result() for _ in profiles]
        prompt = self._build_batch_prompt(profiles)

        attempt = 0
        while attempt < self.max_retries:
            try:
                model = self.model_list[self._model_idx]
                response = self.client.models.generate_content(
                    model=model, contents=prompt, config=self.config,
                )
                raw = response.text.strip()
                match = re.search(r"\[.*\]", raw, re.DOTALL)
                if not match:
                    raise ValueError("JSON array not found in response.")

                parsed = json.loads(match.group())
                if len(parsed) != len(profiles):
                    raise ValueError(f"Expected {len(profiles)} items, got {len(parsed)}")

                results = []
                for item in parsed:
                    clean = empty_result()
                    for key in item:
                        if key in clean:
                            clean[key] = item[key]

                    # Defensively keep raw_skills / skill_category aligned 1:1, then
                    # DERIVE skill_group from skill_category (never asked from Gemini,
                    # so category <-> group can never disagree).
                    skills = clean.get("raw_skills") or []
                    categories = clean.get("skill_category") or []
                    if len(categories) != len(skills):
                        categories = (categories + ["Uncategorized / Others"] * len(skills))[:len(skills)]
                        clean["skill_category"] = categories
                    clean["skill_group"] = [
                        SKILL_CATEGORY_TO_GROUP.get(c, "Others") for c in categories
                    ]

                    # Safety net: force city_name into the closed 34-province enum
                    # regardless of what Gemini actually returned.
                    clean["city_name"] = resolve_city_name(clean.get("city_name"))

                    results.append(clean)

                if self.normalize_entities:
                    results = [self._normalize_result(r) for r in results]

                return results

            except Exception as e:
                err = str(e)
                is_quota = "429" in err or "RESOURCE_EXHAUSTED" in err
                is_5xx = "500" in err or "503" in err or "INTERNAL" in err or "UNAVAILABLE" in err

                if is_quota:
                    print("    ⚠️ Rate limit (429) — rotating API key...")
                    self._switch_api_key()
                    time.sleep(2)
                    # Do NOT increment attempt — key rotation is free

                elif is_5xx:
                    rotated = self._rotate_model()
                    if rotated:
                        print(f"    🔄 503/500 overload — rotated to model: {self._model_label()}")
                    else:
                        wait_time = 5 * (2 ** attempt)
                        print(f"    ⚠️ 503/500 — full model cycle exhausted "
                              f"(attempt {attempt + 1}/{self.max_retries}), waiting {wait_time}s...")
                        time.sleep(wait_time)
                        attempt += 1

                else:
                    print(f"    ❌ Batch failed: {err[:150]}")
                    for r in fallback:
                        r["error_log"] = f"ERROR: {err[:100]}"
                    return fallback

        print(f"    ❌ Max retries reached ({self.max_retries}). Skipping batch.")
        for r in fallback:
            r["error_log"] = "ERROR: max retries exceeded"
        return fallback

    # -------------------------------------------------------------------
    # Orchestration — resumable end-to-end run
    # -------------------------------------------------------------------
    @staticmethod
    def _save(df: pd.DataFrame, output_csv: str):
        out_dir = os.path.dirname(output_csv)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        df.to_csv(output_csv, index=False, encoding="utf-8-sig")

    def run(
        self,
        output_csv: str,
        input_json: Optional[str] = None,
        df: Optional[pd.DataFrame] = None,
    ) -> pd.DataFrame:
        """
        Run (or resume) the extraction pipeline end-to-end.

        - If `output_csv` already exists, resumes from it (auto catch-up).
        - Otherwise loads `input_json`, or uses the given `df`, as a fresh start.
        - Saves a checkpoint to `output_csv` after every extraction batch.

        Returns the final DataFrame.
        """
        # 1. Load input
        if os.path.exists(output_csv):
            df = pd.read_csv(output_csv)
            print(f"📂 Found existing {output_csv}. Resuming pipeline...")
        elif df is not None:
            print("📂 Starting fresh from provided DataFrame.")
        elif input_json:
            is_jsonl = str(input_json).lower().endswith((".jsonl", ".ndjson"))
            try:
                df = pd.read_json(input_json, lines=is_jsonl)
            except ValueError:
                df = pd.read_json(input_json, lines=not is_jsonl)  # fallback: try the other format
            except Exception as e:
                print(f"❌ Failed to load JSON file: {e}")
                return pd.DataFrame()
            print(f"📂 Starting fresh from JSON: {input_json}.")
        else:
            raise ValueError("Provide either an existing output_csv, an input_json path, or a df.")

        # 2. Ensure all output columns exist
        for f in ALL_OUTPUT_FIELDS:
            if f not in df.columns:
                df[f] = None

        # 3. Code-only passthrough fields — filled once, no AI call needed
        for idx in df.index:
            row = df.loc[idx]
            if not self._has_value(row.get("platform")):
                df.at[idx, "platform"] = self.platform
            if not self._has_value(row.get("external_id")):
                df.at[idx, "external_id"] = row.get(self.raw_field_map["external_id"])
            if not self._has_value(row.get("job_url")):
                df.at[idx, "job_url"] = row.get(self.raw_field_map["job_url"])
            # Fallback: some sources (e.g. Facebook) only give a relative post_id,
            # not a full URL — build one from base_url if the caller provided it.
            if not self._has_value(df.at[idx, "job_url"]) and self.base_url:
                ext_id = df.at[idx, "external_id"]
                if self._has_value(ext_id):
                    df.at[idx, "job_url"] = self.base_url.rstrip("/") + "/" + str(ext_id).lstrip("/")
            if not self._has_value(row.get("company_logo_url")):
                df.at[idx, "company_logo_url"] = row.get(self.raw_field_map["company_logo_url"])

        # 4. SMART AUTO-RESUME — a row is "fully processed" if every EXTRACT_ONLY
        #    column has a value AND there's no error_log entry.
        processed_mask = df[EXTRACT_ONLY].notna().all(axis=1) & df["error_log"].isna()
        todo_indices = df.index[~processed_mask].tolist()

        if not todo_indices:
            print("✅ All rows are fully processed. Nothing to do!")
            return df

        print(f"📋 Need to process: {len(todo_indices)} rows")
        start_time = datetime.now()

        # 5. STEP 1 — Relevance check (large batches, lightweight prompt)
        print(f"\n🔍 Step 1: Relevance check ({len(todo_indices)} rows, "
              f"batch_size={self.relevance_batch_size})...")
        relevance_map: dict = {}        # idx -> combined bool (must pass BOTH filters)
        job_relevance_map: dict = {}    # idx -> raw is_job_relevant value, for the column
        rel_batches = list(range(0, len(todo_indices), self.relevance_batch_size))
        for rb_num, chunk_start in enumerate(rel_batches, 1):
            chunk_idx = todo_indices[chunk_start: chunk_start + self.relevance_batch_size]
            profiles_rel = []
            for idx in chunk_idx:
                row = df.loc[idx]
                profiles_rel.append({
                    "idx":             idx,
                    "title":           self._pick(row, "title"),
                    "job_category":    row.get(self.raw_field_map["job_category"], ""),
                    "seniority_level": self._pick(row, "seniority_level"),
                    "job_description": self._pick(row, "job_description"),
                })
            print(f"  Relevance batch {rb_num}/{len(rel_batches)} "
                  f"| key #{self._key_idx + 1} | {self._model_label()}")
            flags = self.check_relevance_batch(profiles_rel)
            for profile, flag in zip(profiles_rel, flags):
                idx = profile["idx"]
                job_relevance_map[idx] = flag["is_job_relevant"]
                relevance_map[idx] = flag["is_job_relevant"] and flag["is_data_relevant"]

        relevant_indices = [i for i in todo_indices if relevance_map.get(i, True)]
        skipped = len(todo_indices) - len(relevant_indices)
        print(f"  ✅ Relevance done: {len(relevant_indices)} relevant, "
              f"{skipped} skipped (is_data_relevant=False)")

        for idx in todo_indices:
            if self.check_job_relevance:
                df.at[idx, "is_job_relevant"] = job_relevance_map.get(idx, True)
            if not relevance_map.get(idx, True):
                df.at[idx, "is_data_relevant"] = False

        if not relevant_indices:
            print("\n✅ No relevant rows to extract. Saving and exiting.")
            self._save(df, output_csv)
            return df

        # 6. STEP 2 — Full extraction (only relevant rows)
        total_batches = (len(relevant_indices) + self.batch_size - 1) // self.batch_size
        print(f"\n⚙️  Step 2: Full extraction ({len(relevant_indices)} rows, "
              f"batch_size={self.batch_size})...")

        for batch_num, chunk_start in enumerate(range(0, len(relevant_indices), self.batch_size), 1):
            chunk_idx = relevant_indices[chunk_start: chunk_start + self.batch_size]
            profiles = []

            for idx in chunk_idx:
                row = df.loc[idx]

                # Build pre_filled: VERIFY_FROM_RAW cols that already have a value
                pre_filled = {}
                for col in VERIFY_FROM_RAW:
                    val = self._pick(row, col, default=None)
                    if self._has_value(val):
                        pre_filled[col] = str(val)

                profiles.append({
                    "idx":               idx,
                    "title":             row.get(self.raw_field_map["title"], ""),
                    "job_category":      row.get(self.raw_field_map["job_category"], ""),
                    "employment_type":   row.get(self.raw_field_map["employment_type"], ""),
                    "seniority_level":   row.get(self.raw_field_map["seniority_level"], ""),
                    "salary":            row.get(self.raw_field_map["salary"], ""),
                    "experience":        str(row.get(self.raw_field_map["experience"], "")),
                    "location":          str(row.get(self.raw_field_map["location"], "")),
                    "benefits":          str(row.get(self.raw_field_map["benefits"], "")),
                    "job_description":   row.get(self.raw_field_map["job_description"], ""),
                    "other_information": row.get(self.raw_field_map["other_information"], ""),
                    "raw_posted_date":   row.get(self.raw_field_map["raw_posted_date"], ""),
                    "raw_due_date":      row.get(self.raw_field_map["raw_due_date"], ""),
                    "pre_filled":        pre_filled,
                })

            print(f"⏳ Batch {batch_num}/{total_batches} | key #{self._key_idx + 1} | {self._model_label()}")
            results = self.process_batch(profiles)

            # 7. Map AI results back to the DataFrame
            for profile, result in zip(profiles, results):
                idx = profile["idx"]
                df.at[idx, "is_data_relevant"] = True
                df.at[idx, "extracted_at"] = datetime.now(timezone.utc).isoformat()
                for field, value in result.items():
                    if field == "is_data_relevant":
                        continue
                    elif field == "error_log":
                        if value:
                            df.at[idx, "error_log"] = value
                        elif pd.notna(df.at[idx, "error_log"]):
                            df.at[idx, "error_log"] = None
                    else:
                        df.at[idx, field] = value

            # 8. Save checkpoint after every extraction batch
            self._save(df, output_csv)
            if self.normalizer:
                self.normalizer.save()
            print(f"  ✅ Saved checkpoint to {output_csv}")

            time.sleep(self.request_delay)  # avoid hitting RPM limits too aggressively

        elapsed = datetime.now() - start_time
        print(f"\n🎉 Done! Total Time: {elapsed}")

        errors = df["error_log"].notna().sum()
        print("── Final Statistics ──")
        if errors > 0:
            print(f"⚠️ {errors} rows failed. Run again to auto-retry them.")
        else:
            print("✅ 100% Complete! Data is ready.")

        return df


# =============================================================================
# 5. ENV CONFIG LOADER  (matches the original API_KEY_01..06 / MODEL_01..05 convention)
# =============================================================================

def load_keys_and_models_from_env() -> tuple[list[str], list[str]]:
    load_dotenv()
    api_keys = [os.getenv(f"API_KEY_{i:02d}") for i in range(1, 7)]
    model_list = [os.getenv(f"MODEL_{i:02d}") for i in range(1, 6)]
    return [k for k in api_keys if k], [m for m in model_list if m]


# =============================================================================
# 6. STANDALONE EXAMPLE (only runs when executed directly, not on import)
# =============================================================================

if __name__ == "__main__":
    extractor = GeminiJobExtractor.from_env(platform="careerviet")
    extractor.run(
        input_json="test/careerviet/raw_data/careerviet_20260523_143910.json",
        output_csv="test/careerviet/processed_data/careerviet_20260523_143910.csv",
    )