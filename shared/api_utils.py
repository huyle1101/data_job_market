import os
import sys
from pathlib import Path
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
from taxonomy import TaxonomyStore
from log_utils import setup_process_log

# =============================================================================
# 0. FINAL OUTPUT SCHEMA (single source of truth for the warehouse table)
# =============================================================================

STG_COLS: list[str] = [
    "extracted_at", "platform", "keyword", "external_id", "job_url", "title",
    "job_description", "benefits",
    "employment_type", "seniority_level", "education_level", "work_type",
    "posted_date", "due_date",
    "min_salary", "max_salary", "is_salary_negotiable",
    "salary_currency", "salary_unit_text",
    "min_experience", "max_experience",
    "city_name", "company_name", "company_logo_url",
    "industries", "industry_category",
    "skills", "skill_category", "proficiency_level",
]

HELPER_COLS: list[str] = ["is_data_relevant", "is_job_relevant", "error_log", "is_processed"]

CITY_NAME_ENUM: list[str] = [
    "Hanoi", "Hue", "Lai Chau", "Dien Bien", "Son La", "Lang Son", "Quang Ninh",
    "Thanh Hoa", "Nghe An", "Ha Tinh", "Cao Bang",
    "Tuyen Quang", "Lao Cai", "Thai Nguyen", "Phu Tho", "Bac Ninh", "Hung Yen",
    "Hai Phong", "Ninh Binh", "Quang Tri", "Da Nang", "Quang Ngai", "Gia Lai",
    "Khanh Hoa", "Lam Dong", "Dak Lak",
    "Ho Chi Minh City", "Dong Nai", "Tay Ninh", "Can Tho", "Vinh Long",
    "Dong Thap", "Ca Mau", "An Giang",
]

# =============================================================================
# 1. SKILL TAXONOMY
# =============================================================================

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

INDUSTRY_CATEGORY_ENUM: list[str] = [
  "Information Technology & Telecommunications",
  "Finance & Banking",
  "Retail & Consumer Goods",
  "Healthcare & Life Sciences",
  "Manufacturing & Production",
  "Logistics & Supply Chain",
  "Education & Training",
  "Real Estate & Construction",
  "Media, Entertainment & Marketing",
  "Business Services & Consulting",
  "Energy, Resources & Utilities",
  "Hospitality, Travel & Tourism"
]

_SKILL_DENYLIST_EXACT: set[str] = {
    "bi developer", "product analyst", "data analyst", "data engineer",
    "data scientist", "business analyst", "project manager", "product manager",
    "qa engineer",
    "ux", "brand", "batch data", "ml pipeline", "model performance",
    "image editing", "customer experience", "customer success",
    "product development", "business insight", "business planning",
    "competitor benchmarking", "customer trend analysis", "campaign planning",
    "market trends", "data features", "business strategy", "360 review",
    "brand awareness",
}

_SKILL_DENYLIST_ROLE_SUFFIXES: tuple[str, ...] = (
    " developer", " analyst", " engineer", " manager", " specialist",
    " officer", " architect", " designer", " consultant", " coordinator",
    " scientist",
)

def _is_denylisted_skill(name: str) -> bool:
    n = re.sub(r"\s+", " ", str(name).strip().lower())
    if n in _SKILL_DENYLIST_EXACT:
        return True
    return any(n.endswith(suf) for suf in _SKILL_DENYLIST_ROLE_SUFFIXES)

# =============================================================================
# 2. OUTPUT SCHEMA (LLM-facing subset)
# =============================================================================

CODE_ONLY_FIELDS: list[str] = [
    "extracted_at", "platform",
]

_NON_GEMINI_FIELDS_STATIC: set[str] = set(CODE_ONLY_FIELDS) | {
    "is_job_relevant",
    "job_description",
    "error_log",
    "is_processed",
}

def compute_gemini_fields(stg_cols: list[str], remain_cols: list[str]) -> list[str]:
    non_gemini = _NON_GEMINI_FIELDS_STATIC | set(remain_cols)
    return sorted(set(stg_cols) - non_gemini)

_PROMPTS_DIR = Path(__file__).resolve().parent

def _load_prompt(name: str) -> str:
    return (_PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")

_FIELD_BLOCK_RE = re.compile(
    r"(.*?)", re.DOTALL
)

_FIELD_GROUPS: dict[str, set[str]] = {
    "skills": {"skills", "skill_category", "proficiency_level"},
    "industries": {"industries", "industry_category"},
}

def _parse_prompt_parts(name: str) -> tuple[str, dict[str, str], str]:
    raw = _load_prompt(name)
    matches = list(_FIELD_BLOCK_RE.finditer(raw))
    if not matches:
        return (raw, {}, "")
    blocks = {m.group(1): m.group(2).strip("\n") for m in matches}
    header = raw[: matches[0].start()].rstrip()
    footer = raw[matches[-1].end():].lstrip()
    return (header, blocks, footer)

def _select_field_blocks(blocks: dict[str, str], gemini_fields: list[str]) -> list[str]:
    wanted = set(gemini_fields)
    return [
        block for key, block in blocks.items()
        if wanted & _FIELD_GROUPS.get(key, {key})
    ]

# =============================================================================
# 3. ENTITY NORMALIZER
# =============================================================================

class EntityNormalizer:
    def __init__(self, alias_path: Optional[str] = None):
        self.alias_path = alias_path
        self.canon: dict[str, dict[str, str]] = {}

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

# =============================================================================
# 4. MAIN EXTRACTOR
# =============================================================================

class GeminiJobExtractor:
    def __init__(
        self,
        api_keys: list[str],
        model_list: list[str],
        platform: str,
        batch_size: int = 5,
        relevance_batch_size: int = 5,
        max_retries: int = 5,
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

        self.log = setup_process_log(platform)

        self._stg_cols: list[str] = list(STG_COLS)
        self._remain_cols: list[str] = []
        self._extract_cols: list[str] = []
        self._gemini_fields: list[str] = compute_gemini_fields(self._stg_cols, self._remain_cols)

        self._key_idx = 0
        self._model_idx = 0
        self.client = genai.Client(api_key=self.api_keys[self._key_idx])
        self.config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=1024),
        )
        self.relevance_config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=2048), 
        )
        self.check_job_relevance = check_job_relevance
        self._prompt_parts_cache: dict[str, tuple[str, dict[str, str], str]] = {}

        # Limit tracking states
        self._exhausted_models: set[int] = set()
        self._keys_exhausted_in_current_cycle: int = 0

        self.canonical_skills_path = canonical_skills_path or str(_SHARED_DIR / "skills_taxonomy.json")
        self.canonical_industries_path = canonical_industries_path or str(_SHARED_DIR / "industries_taxonomy.json")
        self.skills = TaxonomyStore(path=self.canonical_skills_path)
        self.industries = TaxonomyStore(path=self.canonical_industries_path)

        self.log.info(f"{len(self.api_keys)} API key(s) | {len(self.model_list)} model(s): {self.model_list}")
        self.log.info(f"Taxonomy: {len(self.skills)} skills ({self.canonical_skills_path}), "
                      f"{len(self.industries)} industries ({self.canonical_industries_path})")

    @classmethod
    def from_env(cls, platform: str, **kwargs) -> "GeminiJobExtractor":
        api_keys, model_list = load_keys_and_models_from_env()
        return cls(api_keys=api_keys, model_list=model_list, platform=platform, **kwargs)

    # -------------------------------------------------------------------
    # Key & Model Rotation Logic
    # -------------------------------------------------------------------
    def _handle_limit(self) -> bool:
        """Handles 429/503 limits.
        Marks current model, rotates within the same key if possible, 
        or switches key if all models are exhausted.
        Returns True if a full cycle of all keys and models was reached.
        """
        self._exhausted_models.add(self._model_idx)
        
        # 1. Try next unmarked model in the SAME API key
        next_idx = (self._model_idx + 1) % len(self.model_list)
        while next_idx != self._model_idx:
            if next_idx not in self._exhausted_models:
                self._model_idx = next_idx
                self.log.warning(f"429/503 -> Rotated to next model: {self._model_label()} (same API key).")
                return False
            next_idx = (next_idx + 1) % len(self.model_list)
            
        # 2. All models in current key are exhausted -> Switch to NEXT key
        self.log.warning(f"All models exhausted for API Key #{self._key_idx + 1}. Switching to next key.")
        self._key_idx = (self._key_idx + 1) % len(self.api_keys)
        self.client = genai.Client(api_key=self.api_keys[self._key_idx])
        self._exhausted_models.clear()
        self._model_idx = 0
        self.log.warning(f"Rotated to API Key #{self._key_idx + 1}, resetting models to {self._model_label()}.")
        
        self._keys_exhausted_in_current_cycle += 1
        
        # 3. Check full cycle across all keys
        if self._keys_exhausted_in_current_cycle >= len(self.api_keys):
            self.log.error("Full cycle of ALL keys and models reached! Waiting 60s...")
            time.sleep(60)
            self._keys_exhausted_in_current_cycle = 0
            return True # Signal caller to increment attempt counter
            
        return False

    def _reset_cycle_tracking(self):
        """Called upon successful response. Resets the failure tracking."""
        self._exhausted_models.clear()
        self._keys_exhausted_in_current_cycle = 0

    def _model_label(self) -> str:
        return f"{self.model_list[self._model_idx]} [{self._model_idx + 1}/{len(self.model_list)}]"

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

    def _row_to_text(self, row: pd.Series) -> str:
        lines = []
        for col in self._extract_cols:
            if col not in row.index:
                continue
            val = row[col]
            if self._has_value(val):
                lines.append(f"{col}: {val}")
        return "\n".join(lines) if lines else "(no data)"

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
                    model=model, contents=prompt, config=self.relevance_config,
                )
                raw = (response.text or "").strip()
                if not raw:
                    raise ValueError("Empty response from model (thinking budget exhausted or content blocked).")
                start = raw.find("[")
                if start == -1:
                    raise ValueError("No JSON array in relevance response.")
                
                parsed, _end = json.JSONDecoder().raw_decode(raw, start)
                if len(parsed) != len(profiles):
                    raise ValueError(f"Expected {len(profiles)} items, got {len(parsed)}")
                
                self._reset_cycle_tracking()  # Success -> reset failure flags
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
                is_limit = "429" in err or "503" in err or "RESOURCE_EXHAUSTED" in err or "UNAVAILABLE" in err
                is_internal = "500" in err or "INTERNAL" in err

                if is_limit:
                    full_cycle = self._handle_limit()
                    if full_cycle:
                        attempt += 1  # Increment retry limit only if we've completely stalled
                    else:
                        time.sleep(2)
                elif is_internal:
                    wait_time = 5 * (2 ** attempt)
                    self.log.warning(f"Relevance check — 500 Internal Error, waiting {wait_time}s without rotating...")
                    time.sleep(wait_time)
                    attempt += 1
                else:
                    self.log.error(f"Relevance check failed: {err[:100]} — defaulting all to True")
                    return fallback

        self.log.error("Relevance check max retries exceeded — defaulting all to True")
        return fallback

    def _save_taxonomies(self):
        if self.skills.dirty:
            self.skills.save()
        if self.industries.dirty:
            self.industries.save()

    def clear_prompt_cache(self) -> None:
        self._prompt_parts_cache.clear()
        self.log.info("Prompt-parts cache cleared — next build will re-read .md files from disk.")

    def _load_prompt_parts(self, name: str) -> tuple[str, dict[str, str], str]:
        if name not in self._prompt_parts_cache:
            self._prompt_parts_cache[name] = _parse_prompt_parts(name)
        return self._prompt_parts_cache[name]

    def _build_batch_prompt(self, profiles: list[dict]) -> str:
        category_lines = "\n".join(f'  - "{cat}"' for cat in SKILL_CATEGORY_ENUM)
        industry_category_lines = "\n".join(f'  - "{cat}"' for cat in INDUSTRY_CATEGORY_ENUM)
        city_enum_lines = ", ".join(f'"{c}"' for c in CITY_NAME_ENUM)
        blocks = "\n".join(f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles))
        canonical_skills_lines = ", ".join(f'"{s}"' for s in self.skills.canonical_names)
        canonical_industries_lines = ", ".join(f'"{i}"' for i in self.industries.canonical_names)
        keys_list = ", ".join(f'"{f}"' for f in self._gemini_fields)

        header, field_blocks, footer = self._load_prompt_parts("batch_extract")
        body = "\n\n".join(_select_field_blocks(field_blocks, self._gemini_fields))
        template = "\n\n".join([header, body, footer])

        return template.format(
            n=len(profiles),
            keys_list=keys_list,
            category_lines=category_lines,
            industry_category_lines=industry_category_lines,
            city_enum_lines=city_enum_lines,
            canonical_skills_lines=canonical_skills_lines,
            canonical_industries_lines=canonical_industries_lines,
            profiles=blocks,
        )

    def _normalize_result(self, result: dict) -> dict:
        return result

    def process_batch(self, profiles: list[dict]) -> list[dict]:
        empty_result = lambda: {f: None for f in self._gemini_fields}
        fallback = [empty_result() for _ in profiles]
        prompt = self._build_batch_prompt(profiles)

        attempt = 0
        while attempt < self.max_retries:
            try:
                model = self.model_list[self._model_idx]
                response = self.client.models.generate_content(
                    model=model, contents=prompt, config=self.config,
                )
                raw = (response.text or "").strip()
                if not raw:
                    raise ValueError("Empty response from model (thinking budget exhausted or content blocked).")
                start = raw.find("[")
                if start == -1:
                    raise ValueError("JSON array not found in response.")
                
                parsed, _end = json.JSONDecoder().raw_decode(raw, start)

                if len(parsed) != len(profiles):
                    raise ValueError(f"Expected {len(profiles)} items, got {len(parsed)}")

                results = []
                before_skill_ids = set(self.skills.entries.keys())
                before_industry_ids = set(self.industries.entries.keys())

                for item in parsed:
                    clean = empty_result()
                    for key in item:
                        if key in clean:
                            clean[key] = item[key]
                    clean["error_log"] = None

                    skills = clean.get("skills") or []
                    categories = clean.get("skill_category") or []
                    proficiencies_raw = clean.get("proficiency_level") or []

                    if len(categories) != len(skills):
                        categories = (
                            categories + ["Uncategorized / Others"] * len(skills)
                        )[:len(skills)]
                    if len(proficiencies_raw) != len(skills):
                        proficiencies_raw = (
                            proficiencies_raw + ["Not mentioned"] * len(skills)
                        )[:len(skills)]

                    resolved_skills, resolved_categories, resolved_proficiencies = [], [], []
                    for raw_skill, llm_category, llm_proficiency in zip(skills, categories, proficiencies_raw):
                        if _is_denylisted_skill(raw_skill):
                            continue

                        if (
                            str(raw_skill).strip().lower() == "domain knowledge"
                            or str(llm_category).strip().lower() == "domain knowledge"
                        ):
                            resolved_skills.append("Domain Knowledge")
                            resolved_categories.append("Domain Knowledge")
                            resolved_proficiencies.append("Not mentioned")
                            continue

                        canonical, _is_new, _tier = self.skills.resolve(raw_skill, category_hint=llm_category)
                        self.skills.set_category(canonical, llm_category)
                        stored_category = self.skills.category_of(canonical)
                        resolved_skills.append(canonical)
                        resolved_categories.append(stored_category or llm_category or "Uncategorized / Others")
                        resolved_proficiencies.append(llm_proficiency or "Not mentioned")

                    clean["skills"] = resolved_skills
                    clean["skill_category"] = resolved_categories
                    clean["proficiency_level"] = resolved_proficiencies

                    industries = clean.get("industries") or []
                    llm_industry_categories = clean.get("industry_category") or []
                    if len(llm_industry_categories) != len(industries):
                        llm_industry_categories = (
                            llm_industry_categories + [None] * len(industries)
                        )[:len(industries)]

                    resolved_industries, resolved_industry_categories = [], []
                    for raw_industry, llm_category in zip(industries, llm_industry_categories):
                        canonical, _is_new, _tier = self.industries.resolve(raw_industry, category_hint=llm_category)
                        self.industries.set_category(canonical, llm_category)
                        stored_category = self.industries.category_of(canonical)
                        resolved_industries.append(canonical)
                        resolved_industry_categories.append(stored_category or llm_category)

                    clean["industries"] = resolved_industries
                    clean["industry_category"] = resolved_industry_categories

                    results.append(clean)

                results = [self._normalize_result(r) for r in results]

                new_skill_ids = self.skills.entries.keys() - before_skill_ids
                new_industry_ids = self.industries.entries.keys() - before_industry_ids
                if new_skill_ids:
                    new_names = sorted(self.skills.entries[i].canonical for i in new_skill_ids)
                    self.log.info(f"{len(new_names)} new skill(s) added (status=pending_review): "
                                  f"{new_names[:5]}{'...' if len(new_names) > 5 else ''}")
                if new_industry_ids:
                    new_names = sorted(self.industries.entries[i].canonical for i in new_industry_ids)
                    self.log.info(f"{len(new_names)} new industry(ies) added (status=pending_review): "
                                  f"{new_names[:5]}{'...' if len(new_names) > 5 else ''}")
                if self.skills.dirty or self.industries.dirty:
                    self._save_taxonomies()

                self._reset_cycle_tracking() # Success -> reset failure flags
                return results

            except Exception as e:
                err = str(e)
                is_limit = "429" in err or "503" in err or "RESOURCE_EXHAUSTED" in err or "UNAVAILABLE" in err
                is_internal = "500" in err or "INTERNAL" in err

                if is_limit:
                    full_cycle = self._handle_limit()
                    if full_cycle:
                        attempt += 1 # Increment retry limit only if we've completely stalled
                    else:
                        time.sleep(2)
                elif is_internal:
                    wait_time = 5 * (2 ** attempt)
                    self.log.warning(f"Batch — 500 Internal Error, waiting {wait_time}s without rotating...")
                    time.sleep(wait_time)
                    attempt += 1
                else:
                    self.log.error(f"Batch failed: {err[:150]}")
                    for r in fallback:
                        r["error_log"] = f"ERROR: {err[:100]}"
                    return fallback

        self.log.error(f"Max retries reached ({self.max_retries}). Skipping batch.")
        for r in fallback:
            r["error_log"] = "ERROR: max retries exceeded"
        return fallback

    _ARRAY_COLS = ("skills", "skill_category", "proficiency_level", "industries", "industry_category")
    _NUMERIC_COLS = ("min_experience", "max_experience")
    _STRING_COLS = (
        "employment_type", "seniority_level", "education_level", "work_type",
        "is_salary_negotiable", "min_salary", "max_salary",
        "city_name", "company_name",
        "keyword", "platform", "extracted_at", "error_log",
    )

    @staticmethod
    def _save(df: pd.DataFrame, output_parquet: str):
        out_dir = os.path.dirname(output_parquet)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        df = df.copy()

        for col in GeminiJobExtractor._ARRAY_COLS:
            if col in df.columns:
                def _to_list(v):
                    if isinstance(v, list):
                        return v
                    if hasattr(v, "tolist"): 
                        return v.tolist()
                    return []
                df[col] = df[col].apply(_to_list)

        for col in GeminiJobExtractor._NUMERIC_COLS:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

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
        remain_cols: list[str],
        extract_cols: list[str],
        stg_cols: Optional[list[str]] = None,
        input_json: Optional[str] = None,
        df: Optional[pd.DataFrame] = None,
    ) -> tuple[pd.DataFrame, int]:

        stg_cols = list(stg_cols) if stg_cols else list(STG_COLS)
        remain_cols = list(remain_cols)
        extract_cols = list(extract_cols)

        overlap_cols = sorted(set(remain_cols) & set(extract_cols))
        if overlap_cols:
            self.log.debug(
                f"remain_cols ∩ extract_cols = {overlap_cols} "
                f"(sent to Gemini as context only; final values always taken from the source data)"
            )

        self._stg_cols = stg_cols
        self._remain_cols = remain_cols
        self._extract_cols = extract_cols
        self._gemini_fields = compute_gemini_fields(stg_cols, remain_cols)
        self.log.info(f"Gemini will be asked to extract: {self._gemini_fields}")
        self._dump_prompt = os.getenv("DUMP_PROMPT", "0").strip() == "1"

        # 1. Load input
        is_resuming = os.path.exists(output_parquet)
        if is_resuming:
            df = pd.read_parquet(output_parquet)
            self.log.info(f"Found existing checkpoint at {output_parquet}. Resuming pipeline...")
            
            for col in ("is_data_relevant", "is_job_relevant", "is_processed"):
                if col in df.columns:
                    if df[col].dtype != object:
                        df[col] = df[col].astype(object)
                    df[col] = df[col].map(lambda v: {"True": True, "False": False}.get(v, v))
            
            if "is_processed" not in df.columns:
                skipped = df.get("is_data_relevant", pd.Series([True]*len(df))) == False
                done = df.get("extracted_at", pd.Series([None]*len(df))).notna() & df.get("error_log", pd.Series([None]*len(df))).isna()
                df["is_processed"] = skipped | done

        else:
            if df is not None:
                self.log.info("Starting fresh from provided DataFrame.")
            elif input_json:
                is_jsonl = str(input_json).lower().endswith((".jsonl", ".ndjson"))
                try:
                    df = pd.read_json(input_json, lines=is_jsonl)
                except ValueError:
                    df = pd.read_json(input_json, lines=not is_jsonl)
                except Exception as e:
                    self.log.error(f"Failed to load JSON file: {e}")
                    return pd.DataFrame(), 0
                self.log.info(f"Starting fresh from JSON: {input_json}.")
            else:
                raise ValueError("Provide either an existing output_parquet, an input_json path, or a df.")

            missing_cols = sorted(set(stg_cols) - set(df.columns))
            self.log.info(f"Columns not yet present in source data: {missing_cols}")

            for col in remain_cols:
                if col not in df.columns:
                    raise ValueError(f"remain_cols column '{col}' not found in input data.")
            for col in extract_cols:
                if col not in df.columns:
                    raise ValueError(f"extract_cols column '{col}' not found in input data.")

            df_remain = df[remain_cols].copy()
            df = df[extract_cols].copy()
            for col in remain_cols:
                df[col] = df_remain[col]

        # 2. Ensure all stg_cols + helper columns exist (create missing ones as None or False).
        for f in list(stg_cols) + HELPER_COLS:
            if f not in df.columns:
                if f == "is_processed":
                    df[f] = False
                else:
                    df[f] = None

        # 3. Set code-only fields
        if "platform" in df.columns:
            for idx in df.index:
                if not self._has_value(df.at[idx, "platform"]):
                    df.at[idx, "platform"] = self.platform

        # 4. Lọc rows cần xử lý dựa trên cột cờ is_processed
        todo_indices = df.index[df["is_processed"] != True].tolist()

        if not todo_indices:
            self.log.info("All rows are fully processed. Nothing to do!")
            df = self._reorder_and_save(df, stg_cols, output_parquet)
            return df, 1

        self.log.info(f"Need to process: {len(todo_indices)} rows")
        start_time = datetime.now()

        # 5. STEP 1 — Relevance check (fresh run only)
        if not is_resuming:
            self.log.info(f"Step 1: Relevance check ({len(todo_indices)} rows, "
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
                self.log.info(f"Relevance batch {rb_num}/{len(rel_batches)} "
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
            self.log.info(f"Relevance done: {len(relevant_indices)} relevant, "
                f"{skipped} skipped (is_data_relevant=False)")

            for idx in todo_indices:
                if self.check_job_relevance:
                    df.at[idx, "is_job_relevant"] = job_relevance_map.get(idx, True)
                if not relevance_map.get(idx, True):
                    df.at[idx, "is_data_relevant"] = False
                    df.at[idx, "is_processed"] = True

            if not relevant_indices:
                self.log.info("No relevant rows to extract. Saving and exiting.")
                df = self._reorder_and_save(df, stg_cols, output_parquet)
                return df, 1
        else:
            relevant_indices = todo_indices
            self.log.info(f"Catchup mode: skipping relevance check, retrying {len(todo_indices)} failed rows...")

        # 6. STEP 2 — Full extraction
        total_batches = (len(relevant_indices) + self.batch_size - 1) // self.batch_size
        self.log.info(f"Step 2: Full extraction ({len(relevant_indices)} rows, "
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

            self.log.info(f"Batch {batch_num}/{total_batches} | key #{self._key_idx + 1} | {self._model_label()}")

            if self._dump_prompt and batch_num == 1:
                _diag_prompt = self._build_batch_prompt(profiles)
                self.log.debug(
                    f"[DUMP_PROMPT] Full prompt for batch 1 "
                    f"({len(_diag_prompt)} chars):\n{_diag_prompt}"
                )
                self._dump_prompt = False

            results = self.process_batch(profiles)

            # 7. Map AI results back to the DataFrame
            for profile, result in zip(profiles, results):
                idx = profile["idx"]
                df.at[idx, "is_data_relevant"] = True
                df.at[idx, "extracted_at"] = datetime.now(timezone.utc).isoformat()
                
                error_msg = result.get("error_log")
                if error_msg:
                    df.at[idx, "error_log"] = error_msg
                    df.at[idx, "is_processed"] = False
                else:
                    df.at[idx, "error_log"] = None
                    df.at[idx, "is_processed"] = True

                for field, value in result.items():
                    if field in ("is_data_relevant", "error_log", "is_processed"):
                        continue
                    if df[field].dtype != object:
                        df[field] = df[field].astype(object)
                    df.at[idx, field] = value

            # 8. Save checkpoint
            self._save(df, output_parquet)
            self.log.debug(f"Saved checkpoint to {output_parquet}")

            time.sleep(self.request_delay)

        elapsed = datetime.now() - start_time
        self.log.info(f"Done! Total time: {elapsed}")

        errors = (df["is_processed"] == False).sum()
        if errors > 0:
            self.log.warning(f"{errors} rows failed. Run again to auto-retry them.")
        else:
            self.log.info("100% complete! Data is ready.")

        status = 1 if errors == 0 else 0
        df = self._reorder_and_save(df, stg_cols, output_parquet)
        return df, status

    @staticmethod
    def _reorder_and_save(df: pd.DataFrame, stg_cols: list[str], output_parquet: str) -> pd.DataFrame:
        ordered = [c for c in stg_cols if c in df.columns] + [c for c in df.columns if c not in stg_cols]
        df = df[ordered]
        GeminiJobExtractor._save(df, output_parquet)
        return df

def load_keys_and_models_from_env() -> tuple[list[str], list[str]]:
    load_dotenv()
    api_keys = [os.getenv(f"API_KEY_{i:02d}") for i in range(1, 7)]
    model_list = [os.getenv(f"MODEL_{i:02d}") for i in range(1, 6)]
    return [k for k in api_keys if k], [m for m in model_list if m]