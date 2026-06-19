import os
import sys
from pathlib import Path

# shared/ is where config.py lives — add it to sys.path so `from config import ...`
# works regardless of cwd or how the module is imported.
_SHARED_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_SHARED_DIR))

import re
import json
import time
import unicodedata
from datetime import datetime, timezone
from typing import Optional
import pandas as pd
from google import genai
from google.genai import types
from dotenv import load_dotenv
import difflib
from config import CANONICAL_SKILLS, CANONICAL_INDUSTRIES, INDUSTRY_CATEGORY_MAP

# =============================================================================
# 1. SKILL TAXONOMY
# =============================================================================

# Categories the LLM classifies each extracted skill into (1:1, same order, as
# skills). NOTE: the higher-level "skill_group" rollup that used to sit
# on top of this has been retired — skill_category is now the only
# classification level, and it is no longer mapped to anything else.
SKILL_CATEGORY_ENUM: list[str] = [
    "Programming Language",
    "Database & Storage",
    "Data Integration & Orchestration",
    "BI And Visualization",
    "Data Storytelling",
    "Machine Learning, AI & Data Science",
    "Mathematics & Statistics",
    "Software Engineering Principles",
    "Cloud Platform",
    "DevOps & SysAdmin",
    "Data Governance & Management",
    "Domain Knowledge",
    "Soft Skill",
    "Foreign Language",
    "Uncategorized / Others",
]


# =============================================================================
# 2. OUTPUT SCHEMA
# =============================================================================

# Columns handled entirely by code — never sent to Gemini.
CODE_ONLY_FIELDS: list[str] = [
    "extracted_at", "platform",
]

# All columns Gemini is asked to extract — every key here is something the LLM
# directly produces, hence the "_extracted" suffix on each one.
# NOTE: job_description is intentionally excluded — it comes directly from the
# source row and is NOT asked back from Gemini (avoids truncation issues).
GEMINI_FIELDS: list[str] = [
    "is_data_relevant",
    "external_id", "job_url", "title", "benefits",
    "employment_type", "seniority_level", "education_level",
    "work_type",
    "posted_date", "due_date",
    "min_salary", "max_salary", "is_salary_negotiable",
    "min_experience", "max_experience",
    "city_name", "region", "company_name", "company_logo_url",
    "industries", "skills", "skill_category", "proficiency_level",
    "keyword",
]

# Final column order for the output DataFrame / Parquet.
# industry_category is derived entirely in code from industries (via
# INDUSTRY_CATEGORY_MAP), so it has no "_extracted" suffix — it isn't itself
# something the LLM produced, just like skill_group never was.
ALL_OUTPUT_FIELDS: list[str] = [
    "is_data_relevant", "is_job_relevant",
    "extracted_at", "platform", "keyword",
    "external_id", "job_url",
    "title", "job_description", "benefits",
    "employment_type", "seniority_level", "education_level",
    "work_type",
    "posted_date", "due_date",
    "min_salary", "max_salary", "is_salary_negotiable",
    "min_experience", "max_experience",
    "city_name", "region", "company_name", "company_logo_url",
    "industries", "industry_category",
    "skills", "skill_category", "proficiency_level",
    "error_log",
]

# Fields that Gemini must extract (all of GEMINI_FIELDS minus the pure code-only ones).
EXTRACT_ONLY: list[str] = [f for f in GEMINI_FIELDS if f not in CODE_ONLY_FIELDS]


_PROMPT_CACHE: dict[str, str] = {}
_PROMPTS_DIR = Path(__file__).resolve().parent  # .md files live directly in shared/

def _load_prompt(name: str) -> str:
    if name not in _PROMPT_CACHE:
        _PROMPT_CACHE[name] = (_PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    return _PROMPT_CACHE[name]


# =============================================================================
# 3. ENTITY NORMALIZER
# =============================================================================
# Still used for company_name only. Skills and industries are no
# longer routed through this runtime alias-store — they're matched directly
# against the canonical set/list loaded from config.py (see section 4 below),
# which gives a real, curated vocabulary instead of an empirically-grown bucket.

class EntityNormalizer:
    def __init__(self, alias_path: Optional[str] = None):
        self.alias_path = alias_path
        self.canon: dict[str, dict[str, str]] = {"company_name": {}}
        self._load()

    def _load(self):
        if self.alias_path and os.path.exists(self.alias_path):
            try:
                with open(self.alias_path, "r", encoding="utf-8") as f:
                    self.canon = json.load(f)
            except (json.JSONDecodeError, OSError):
                pass

    def save(self):
        if not self.alias_path:
            return
        os.makedirs(os.path.dirname(self.alias_path) or ".", exist_ok=True)
        with open(self.alias_path, "w", encoding="utf-8") as f:
            json.dump(self.canon, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _key(value: str) -> str:
        if not value:
            return ""
        s = value.replace("đ", "d").replace("Đ", "D")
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
        if not value or not str(value).strip():
            return value
        value = str(value).strip()
        key = self._key(value)
        if not key:
            return value

        bucket = self.canon.setdefault(namespace, {})
        if key in bucket:
            return bucket[key]

        best_key, best_score = None, 0.0
        for existing_key in bucket:
            score = difflib.SequenceMatcher(None, key, existing_key).ratio()
            if score > best_score:
                best_key, best_score = existing_key, score

        if best_key and best_score >= threshold:
            canonical = bucket[best_key]
            bucket[key] = canonical
            return canonical

        bucket[key] = value
        return value


# =============================================================================
# 3b. CITY_NAME ENUM (Vietnam's 34 provinces after the 2025 merger)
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

_CITY_ENUM_LOOKUP: dict[str, str] = {EntityNormalizer._key(c): c for c in CITY_NAME_ENUM}


def resolve_city_name(raw_value) -> Optional[str]:
    if not raw_value or not str(raw_value).strip():
        return None
    key = EntityNormalizer._key(str(raw_value))
    if not key:
        return None
    if key in _CITY_ENUM_LOOKUP:
        return _CITY_ENUM_LOOKUP[key]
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
        batch_size: int = 10,
        relevance_batch_size: int = 20,
        max_retries: int = 5,
        normalize_entities: bool = True,
        alias_store_path: Optional[str] = None,
        request_delay: float = 2.0,
        check_job_relevance: bool = False,
        canonical_skills_path: Optional[str] = None,
        canonical_industries_path: Optional[str] = None,
    ):
        self.api_keys = [k for k in api_keys if k]
        if not self.api_keys:
            raise ValueError("No valid Gemini API key provided.")
        self.model_list = [m for m in model_list if m]
        if not self.model_list:
            raise ValueError("No valid Gemini model provided.")

        self.platform = platform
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
        # Company names still go through the runtime alias-store normalizer.
        self.normalizer = EntityNormalizer(alias_store_path) if normalize_entities else None
        self.check_job_relevance = check_job_relevance

        # ---- Canonical SKILLS: a set, growable at runtime ----
        self.canonical_skills: set[str] = set(CANONICAL_SKILLS)
        self.canonical_skills_path = canonical_skills_path
        if canonical_skills_path and os.path.exists(canonical_skills_path):
            with open(canonical_skills_path, encoding="utf-8") as f:
                extra = json.load(f)
            self.canonical_skills |= set(extra)
        # Lowercase lookup for exact post-processing dedup only (no fuzzy).
        self._skill_lower_to_canonical: dict[str, str] = {
            s.lower(): s for s in self.canonical_skills
        }

        # ---- Canonical INDUSTRIES: a list, growable at runtime ----
        self.canonical_industries: list[str] = list(CANONICAL_INDUSTRIES)
        self.canonical_industries_path = canonical_industries_path
        if canonical_industries_path and os.path.exists(canonical_industries_path):
            with open(canonical_industries_path, encoding="utf-8") as f:
                extra = json.load(f)
            existing = {i.lower() for i in self.canonical_industries}
            self.canonical_industries += [i for i in extra if i.lower() not in existing]
        self._industry_lower_to_canonical: dict[str, str] = {
            i.lower(): i for i in self.canonical_industries
        }

        # Leaf industry -> parent industry_category, derived from config.py's grouping.
        self._industry_key_to_category: dict[str, str] = {
            EntityNormalizer._key(leaf): category
            for category, leaves in INDUSTRY_CATEGORY_MAP.items()
            for leaf in leaves
        }

        print(f"🔑 {len(self.api_keys)} API key(s) | 🧠 {len(self.model_list)} model(s): {self.model_list}")

    @classmethod
    def from_env(cls, platform: str, **kwargs) -> "GeminiJobExtractor":
        api_keys, model_list = load_keys_and_models_from_env()
        return cls(api_keys=api_keys, model_list=model_list, platform=platform, **kwargs)

    # -------------------------------------------------------------------
    # Key / model rotation
    # -------------------------------------------------------------------
    def _switch_api_key(self):
        self._key_idx = (self._key_idx + 1) % len(self.api_keys)
        self.client = genai.Client(api_key=self.api_keys[self._key_idx])
        print(f"    🔄 Rotated to API Key #{self._key_idx + 1}")

    def _rotate_model(self) -> bool:
        next_idx = (self._model_idx + 1) % len(self.model_list)
        if next_idx == 0:
            self._model_idx = 0
            return False
        self._model_idx = next_idx
        return True

    def _model_label(self) -> str:
        return f"{self.model_list[self._model_idx]} [{self._model_idx + 1}/{len(self.model_list)}]"

    # -------------------------------------------------------------------
    # Helpers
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

    @staticmethod
    def _row_to_text(row: pd.Series) -> str:
        """Serialize only source/input columns of a row as a plain-text block for the prompt.

        Excludes already-extracted output fields to prevent Gemini from being
        confused by partially-filled output data and to keep prompts short.
        The description column is included as-is so Gemini can read it for
        extraction, but Gemini is NOT asked to return it in the output JSON.
        """
        # Only send raw source columns — skip anything that is an output field
        skip_cols = set(GEMINI_FIELDS) | set(CODE_ONLY_FIELDS) | {
            "is_job_relevant", "error_log", "industry_category",
        }
        lines = []
        for col, val in row.items():
            if col in skip_cols:
                continue
            if GeminiJobExtractor._has_value(val):
                lines.append(f"{col}: {val}")
        return "\n".join(lines) if lines else "(no data)"

    # -------------------------------------------------------------------
    # STEP 1 — Relevance check
    # -------------------------------------------------------------------
    def _build_relevance_prompt(self, profiles: list[dict]) -> str:
        blocks = "\n".join(f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles))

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

        return _load_prompt("relevance_prompt").format(
            n=len(profiles),
            job_relevance_key=job_relevance_key,
            job_relevance_rules=job_relevance_rules,
            profiles=blocks,
        )

    def check_relevance_batch(self, profiles: list[dict]) -> list[dict]:
        fallback = [
            {"is_data_relevant": True, "is_job_relevant": True}
            for _ in profiles
        ]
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
    # Canonical matching — skills & industries
    # LLM handles semantic normalization via the prompt (canonical lists are
    # injected directly). Post-processing here only does exact case-insensitive
    # dedup and new-term registration — no fuzzy string matching.
    # -------------------------------------------------------------------
    def _resolve_skill(self, skill: str) -> str:
        """Exact-match (case-insensitive) against the canonical skill set.
        If matched, return the canonical casing. If genuinely new, register
        it and return the LLM's own wording.
        """
        if not skill or not str(skill).strip():
            return skill
        skill = str(skill).strip()
        canonical = self._skill_lower_to_canonical.get(skill.lower())
        if canonical:
            return canonical
        # Genuinely new — register and return as-is.
        self.canonical_skills.add(skill)
        self._skill_lower_to_canonical[skill.lower()] = skill
        return skill

    def _resolve_industry(self, industry: str) -> str:
        """Same idea as _resolve_skill, but against the canonical industries list."""
        if not industry or not str(industry).strip():
            return industry
        industry = str(industry).strip()
        canonical = self._industry_lower_to_canonical.get(industry.lower())
        if canonical:
            return canonical
        # Genuinely new — register and return as-is.
        self.canonical_industries.append(industry)
        self._industry_lower_to_canonical[industry.lower()] = industry
        return industry

    def _industry_category_for(self, industry: Optional[str]) -> Optional[str]:
        """Look up the parent industry_category for an (already-mapped) industry.
        Returns None for freshly-extracted industries that aren't in any of the
        12 known parent categories yet."""
        if not industry:
            return None
        return self._industry_key_to_category.get(EntityNormalizer._key(industry))

    def _save_canonical_lists(self):
        """Persist newly discovered skills/industries back to disk.

        Two things happen:
        1. The runtime JSON override files (canonical_skills_path /
           canonical_industries_path) are updated — fast-path for next startup.
        2. config.py is updated in-place so the canonical sets survive across
           environments without depending on the JSON override files.
        """
        if self.canonical_skills_path:
            os.makedirs(os.path.dirname(self.canonical_skills_path) or ".", exist_ok=True)
            with open(self.canonical_skills_path, "w", encoding="utf-8") as f:
                json.dump(sorted(self.canonical_skills), f, ensure_ascii=False, indent=2)
        if self.canonical_industries_path:
            os.makedirs(os.path.dirname(self.canonical_industries_path) or ".", exist_ok=True)
            with open(self.canonical_industries_path, "w", encoding="utf-8") as f:
                json.dump(self.canonical_industries, f, ensure_ascii=False, indent=2)

        # ── Update config.py in-place ──────────────────────────────────────
        config_path = _SHARED_DIR / "config.py"
        if not config_path.exists():
            return  # config.py not found — skip silently

        try:
            original = config_path.read_text(encoding="utf-8")
            updated = original

            # Rewrite CANONICAL_SKILLS
            # Use greedy .*  (not .*?) so the pattern spans the entire multi-line
            # list all the way to its LAST closing bracket, not the first one.
            sorted_skills = sorted(self.canonical_skills)
            skills_repr = "[\n" + "".join(f'    "{s}",\n' for s in sorted_skills) + "]"
            updated = re.sub(
                r"(?s)CANONICAL_SKILLS\s*=\s*\[.*\]",
                f"CANONICAL_SKILLS = {skills_repr}",
                updated,
            )

            # Rewrite CANONICAL_INDUSTRIES (preserve order)
            industries_repr = "[\n" + "".join(f'    "{i}",\n' for i in self.canonical_industries) + "]"
            updated = re.sub(
                r"(?s)CANONICAL_INDUSTRIES\s*=\s*\[.*\]",
                f"CANONICAL_INDUSTRIES = {industries_repr}",
                updated,
            )

            if updated != original:
                config_path.write_text(updated, encoding="utf-8")
                print("    💾 config.py updated with new canonical skills/industries.")
        except Exception as exc:  # noqa: BLE001
            print(f"    ⚠️  Could not update config.py: {exc}")

    # -------------------------------------------------------------------
    # STEP 2 — Full extraction
    # -------------------------------------------------------------------
    def _build_batch_prompt(self, profiles: list[dict]) -> str:
        category_lines = "\n".join(f'  - "{cat}"' for cat in SKILL_CATEGORY_ENUM)
        city_enum_lines = ", ".join(f'"{c}"' for c in CITY_NAME_ENUM)
        blocks = "\n".join(f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles))

        # Inject canonical lists so the LLM normalizes skill/industry names
        # directly — no post-hoc fuzzy matching needed.
        canonical_skills_lines = ", ".join(f'"{s}"' for s in sorted(self.canonical_skills))
        canonical_industries_lines = ", ".join(f'"{i}"' for i in self.canonical_industries)

        return _load_prompt("batch_extract").format(
            n=len(profiles),
            category_lines=category_lines,
            city_enum_lines=city_enum_lines,
            canonical_skills_lines=canonical_skills_lines,
            canonical_industries_lines=canonical_industries_lines,
            profiles=blocks,
        )

    def _normalize_result(self, result: dict) -> dict:
        if not self.normalizer:
            return result
        if result.get("company_name"):
            result["company_name"] = self.normalizer.resolve(
                "company_name", result["company_name"], threshold=0.88
            )
        return result

    def process_batch(self, profiles: list[dict]) -> list[dict]:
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
                before_skills = set(self.canonical_skills)
                before_industries = list(self.canonical_industries)

                for item in parsed:
                    clean = empty_result()
                    for key in item:
                        if key in clean:
                            clean[key] = item[key]
                    clean["error_log"] = None

                    # ---- Skills: exact-match against canonical set (LLM already normalized) ----
                    skills = clean.get("skills") or []
                    resolved_skills = [self._resolve_skill(s) for s in skills]
                    clean["skills"] = resolved_skills

                    # Keep skills / skill_category / proficiency_level aligned 1:1
                    categories = clean.get("skill_category") or []
                    if len(categories) != len(resolved_skills):
                        categories = (
                            categories + ["Uncategorized / Others"] * len(resolved_skills)
                        )[:len(resolved_skills)]
                        clean["skill_category"] = categories

                    proficiencies = clean.get("proficiency_level") or []
                    if len(proficiencies) != len(resolved_skills):
                        proficiencies = (
                            proficiencies + ["Not mentioned"] * len(resolved_skills)
                        )[:len(resolved_skills)]
                        clean["proficiency_level"] = proficiencies

                    # ---- Industries: exact-match, then derive industry_category ----
                    industries = clean.get("industries") or []
                    mapped_industries = [self._resolve_industry(i) for i in industries]
                    clean["industries"] = mapped_industries
                    clean["industry_category"] = [
                        self._industry_category_for(i) for i in mapped_industries
                    ]

                    # Force city_name into the closed 34-province enum
                    clean["city_name"] = resolve_city_name(clean.get("city_name"))

                    results.append(clean)

                if self.normalize_entities:
                    results = [self._normalize_result(r) for r in results]

                new_skills_this_batch = sorted(self.canonical_skills - before_skills)
                new_industries_this_batch = [
                    i for i in self.canonical_industries if i not in before_industries
                ]

                if new_skills_this_batch or new_industries_this_batch:
                    if new_skills_this_batch:
                        print(f"    📚 {len(new_skills_this_batch)} new skill(s) added to canonical set: "
                              f"{new_skills_this_batch}{'...' if len(new_skills_this_batch) > 5 else ''}")
                    if new_industries_this_batch:
                        print(f"    📚 {len(new_industries_this_batch)} new industry(ies) added to canonical list: "
                              f"{new_industries_this_batch}{'...' if len(new_industries_this_batch) > 5 else ''}")
                    self._save_canonical_lists()

                return results

            except Exception as e:
                err = str(e)
                is_quota = "429" in err or "RESOURCE_EXHAUSTED" in err
                is_5xx = "500" in err or "503" in err or "INTERNAL" in err or "UNAVAILABLE" in err

                if is_quota:
                    print("    ⚠️ Rate limit (429) — rotating API key...")
                    self._switch_api_key()
                    time.sleep(2)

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
    # Columns that must contain lists (never NaN/None) for parquet to write cleanly.
    _ARRAY_COLS = ("skills", "skill_category", "proficiency_level", "industries", "industry_category")

    # Columns that must be numeric floats (nullable) — never bytes/mixed types.
    _NUMERIC_COLS = ("min_salary", "max_salary", "min_experience", "max_experience")
    # Columns that must be plain strings (nullable).
    _STRING_COLS = (
        "external_id", "job_url", "title", "benefits",
        "employment_type", "seniority_level", "education_level", "work_type",
        "posted_date", "due_date", "is_salary_negotiable",
        "city_name", "region", "company_name", "company_logo_url",
        "keyword", "platform", "extracted_at", "error_log",
        "is_data_relevant", "is_job_relevant",
    )

    @staticmethod
    def _save(df: pd.DataFrame, output_parquet: str):
        out_dir = os.path.dirname(output_parquet)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        df = df.copy()

        # 1. Coerce every array column so nulls become [] before writing.
        #    Parquet (pyarrow) cannot mix list and non-list values in the same column.
        for col in GeminiJobExtractor._ARRAY_COLS:
            if col in df.columns:
                df[col] = df[col].apply(
                    lambda v: v if isinstance(v, list) else []
                )

        # 2. Coerce numeric columns: convert anything non-numeric to NaN.
        #    ArrowTypeError fires when a column has dtype=object but contains
        #    a mix of float/int and bytes (or other non-numeric types).
        for col in GeminiJobExtractor._NUMERIC_COLS:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        # 3. Coerce scalar string columns: bytes or other non-str values
        #    get converted to str; true nulls stay as None/NaN.
        for col in GeminiJobExtractor._STRING_COLS:
            if col in df.columns:
                def _to_str_or_null(v):
                    if v is None:
                        return None
                    try:
                        if pd.isna(v):
                            return None
                    except (TypeError, ValueError):
                        pass
                    if isinstance(v, bytes):
                        return v.decode("utf-8", errors="replace")
                    return str(v) if not isinstance(v, str) else v
                df[col] = df[col].apply(_to_str_or_null)

        df.to_parquet(output_parquet, index=False)

    def run(
        self,
        output_parquet: str,
        input_json: Optional[str] = None,
        df: Optional[pd.DataFrame] = None,
    ) -> pd.DataFrame:
        # 1. Load input
        is_resuming = os.path.exists(output_parquet)
        if is_resuming:
            df = pd.read_parquet(output_parquet)
            print(f"📂 Found existing {output_parquet}. Resuming pipeline...")
        elif df is not None:
            print("📂 Starting fresh from provided DataFrame.")
        elif input_json:
            is_jsonl = str(input_json).lower().endswith((".jsonl", ".ndjson"))
            try:
                df = pd.read_json(input_json, lines=is_jsonl)
            except ValueError:
                df = pd.read_json(input_json, lines=not is_jsonl)
            except Exception as e:
                print(f"❌ Failed to load JSON file: {e}")
                return pd.DataFrame()
            print(f"📂 Starting fresh from JSON: {input_json}.")
        else:
            raise ValueError("Provide either an existing output_parquet, an input_json path, or a df.")

        # 2. Ensure all output columns exist (create missing ones as None).
        # NOTE: job_description is NOT in GEMINI_FIELDS — it is read from the
        # source row directly and never overwritten by the AI extraction step.
        for f in ALL_OUTPUT_FIELDS:
            if f not in df.columns:
                df[f] = None

        # 3. Set code-only fields
        for idx in df.index:
            if not self._has_value(df.at[idx, "platform"]):
                df.at[idx, "platform"] = self.platform

        # 4. Determine rows to process
        if is_resuming:
            todo_indices = df.index[df["error_log"].notna()].tolist()
        else:
            processed_mask = df[EXTRACT_ONLY].notna().all(axis=1) & df["error_log"].isna()
            todo_indices = df.index[~processed_mask].tolist()

        if not todo_indices:
            print("✅ All rows are fully processed. Nothing to do!")
            return df

        print(f"📋 Need to process: {len(todo_indices)} rows")
        start_time = datetime.now()

        # 5. STEP 1 — Relevance check (fresh run only)
        if not is_resuming:
            print(f"\n🔍 Step 1: Relevance check ({len(todo_indices)} rows, "
                f"batch_size={self.relevance_batch_size})...")
            relevance_map: dict = {}
            job_relevance_map: dict = {}
            rel_batches = list(range(0, len(todo_indices), self.relevance_batch_size))
            for rb_num, chunk_start in enumerate(rel_batches, 1):
                chunk_idx = todo_indices[chunk_start: chunk_start + self.relevance_batch_size]
                profiles_rel = []
                for idx in chunk_idx:
                    row = df.loc[idx]
                    profiles_rel.append({
                        "idx": idx,
                        "raw_text": self._row_to_text(row),
                    })
                print(f"  Relevance batch {rb_num}/{len(rel_batches)} "
                    f"| key #{self._key_idx + 1} | {self._model_label()}")
                flags = self.check_relevance_batch(profiles_rel)
                for profile, flag in zip(profiles_rel, flags):
                    idx = profile["idx"]
                    job_relevance_map[idx] = flag["is_job_relevant"]
                    relevance_map[idx] = (
                        flag["is_job_relevant"] and flag["is_data_relevant"]
                    )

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
                self._save(df, output_parquet)
                return df
        else:
            relevant_indices = todo_indices
            print(f"\n🔁 Catchup mode: skipping relevance check, retrying {len(todo_indices)} failed rows...")

        # 6. STEP 2 — Full extraction
        total_batches = (len(relevant_indices) + self.batch_size - 1) // self.batch_size
        print(f"\n⚙️  Step 2: Full extraction ({len(relevant_indices)} rows, "
            f"batch_size={self.batch_size})...")

        for batch_num, chunk_start in enumerate(range(0, len(relevant_indices), self.batch_size), 1):
            chunk_idx = relevant_indices[chunk_start: chunk_start + self.batch_size]
            profiles = []

            for idx in chunk_idx:
                row = df.loc[idx]
                profiles.append({
                    "idx": idx,
                    "raw_text": self._row_to_text(row),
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
                        # Ensure column dtype can hold the value (e.g. string into
                        # float64 column, or list into any non-object column).
                        if df[field].dtype != object:
                            df[field] = df[field].astype(object)
                        df.at[idx, field] = value

            # 8. Save checkpoint
            self._save(df, output_parquet)
            if self.normalizer:
                self.normalizer.save()
            print(f"  ✅ Saved checkpoint to {output_parquet}")

            time.sleep(self.request_delay)

        elapsed = datetime.now() - start_time
        print(f"\n🎉 Done! Total Time: {elapsed}")

        errors = df["error_log"].notna().sum()
        print("── Final Statistics ──")
        if errors > 0:
            print(f"⚠️ {errors} rows failed. Run again to auto-retry them.")
        else:
            print("✅ 100% Complete! Data is ready.")

        status = 1 if errors == 0 else 0
        return df, status


# =============================================================================
# 5. ENV CONFIG LOADER
# =============================================================================

def load_keys_and_models_from_env() -> tuple[list[str], list[str]]:
    load_dotenv()
    api_keys = [os.getenv(f"API_KEY_{i:02d}") for i in range(1, 7)]
    model_list = [os.getenv(f"MODEL_{i:02d}") for i in range(1, 6)]
    return [k for k in api_keys if k], [m for m in model_list if m]


# =============================================================================
# 6. STANDALONE EXAMPLE
# =============================================================================

# if __name__ == "__main__":
#     extractor = GeminiJobExtractor.from_env(platform="careerviet")
#     extractor.run(
#         input_json="test/careerviet/raw_data/careerviet_20260523_143910.json",
#         output_parquet="test/careerviet/processed_data/careerviet_20260523_143910.parquet",
#     )