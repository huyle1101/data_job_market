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

# STG_COLS = the destination/warehouse ("stg") schema — every column that MUST
# exist in the final output Parquet file (see the staging-table screenshot).
# This is just the DEFAULT; GeminiJobExtractor.run() accepts its own stg_cols
# per call so different processing scripts can target a different schema
# without editing this file.
STG_COLS: list[str] = [
    "extracted_at", "platform", "keyword", "external_id", "job_url", "title",
    "job_description", "benefits",
    "employment_type", "seniority_level", "education_level", "work_type",
    "posted_date", "due_date",
    "min_salary", "max_salary", "is_salary_negotiable",
    "salary_currency", "salary_unit_text",
    "min_experience", "max_experience",
    "city_name", "region", "company_name", "company_logo_url",
    "industries", "industry_category",
    "skills", "skill_category", "proficiency_level",
]

# Bookkeeping / pipeline-internal columns. These are NOT part of the
# warehouse "stg" schema (not required in STG_COLS) but the run() loop still
# needs them on the working DataFrame to track progress and resume safely.
# They are allowed to remain in the saved Parquet alongside stg_cols.
HELPER_COLS: list[str] = ["is_data_relevant", "is_job_relevant", "error_log"]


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


# -----------------------------------------------------------------------------
# Job-title / generic-business-buzzword denylist.
# These are not skills (they're role names or vague outcome/department nouns),
# but the LLM doesn't reliably honor the prompt's EXCLUDE instruction for them
# on its own — so this is a code-side safety net, checked BEFORE taxonomy
# resolve(), so a denylisted term never enters skills_taxonomy.json at all.
# -----------------------------------------------------------------------------
_SKILL_DENYLIST_EXACT: set[str] = {
    # job titles / roles — describe a position, not a skill
    "bi developer", "product analyst", "data analyst", "data engineer",
    "data scientist", "business analyst", "project manager", "product manager",
    "qa engineer",
    # generic business/department buzzwords — not actionable skills
    "ux", "brand", "batch data", "ml pipeline", "model performance",
    "image editing", "customer experience", "customer success",
    "product development", "business insight", "business planning",
    "competitor benchmarking", "customer trend analysis", "campaign planning",
    "market trends", "data features", "business strategy", "360 review",
    "brand awareness",
}

# Suffix-based catch-all for role/job-title patterns not already in the exact
# list above (e.g. "<Anything> Developer/Analyst/Engineer/Manager...").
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

# Columns handled entirely by code — never sent to Gemini, regardless of
# which stg_cols a given run() call uses.
CODE_ONLY_FIELDS: list[str] = [
    "extracted_at", "platform",
]

# Field names that are never asked from Gemini even though they may appear
# in stg_cols — either because code sets/derives them, or because they're
# read straight from the source row instead of being re-asked.
_NON_GEMINI_FIELDS_STATIC: set[str] = set(CODE_ONLY_FIELDS) | {
    "is_job_relevant",     # only set when check_job_relevance=True (Step 1)
    "job_description",     # comes straight from the source row, not re-asked
    "error_log",            # set by code on extraction failure
}


def compute_gemini_fields(stg_cols: list[str], remain_cols: list[str]) -> list[str]:
    """The columns Gemini is actually asked to extract for a given run.

    = stg_cols                          (the destination schema)
      MINUS remain_cols                 (untouched passthrough columns)
      MINUS the static code/derived set above

    remain_cols is subtracted on top of the static set so that any stg_cols
    entry a process script chooses to source directly (e.g. company_logo_url,
    salary_currency, ...) is automatically excluded from the LLM request
    without needing to be hardcoded here.
    """
    non_gemini = _NON_GEMINI_FIELDS_STATIC | set(remain_cols)
    return sorted(set(stg_cols) - non_gemini)


_PROMPT_CACHE: dict[str, str] = {}
_PROMPTS_DIR = Path(__file__).resolve().parent  # .md files live directly in shared/

def _load_prompt(name: str) -> str:
    if name not in _PROMPT_CACHE:
        _PROMPT_CACHE[name] = (_PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    return _PROMPT_CACHE[name]

_FIELD_BLOCK_RE = re.compile(
    r"<!--\s*FIELD:\s*(\w+)\s*-->(.*?)<!--\s*/FIELD\s*-->", re.DOTALL
)

# Fields that are always requested as one inseparable group (parallel
# arrays) — if ANY member of the group is in self._gemini_fields, the
# whole group's instruction block is included.
_FIELD_GROUPS: dict[str, set[str]] = {
    "skills": {"skills", "skill_category", "proficiency_level"},
    "industries": {"industries", "industry_category"},
}

_PROMPT_PARTS_CACHE: dict[str, tuple[str, dict[str, str], str]] = {}

def _load_prompt_parts(name: str) -> tuple[str, dict[str, str], str]:
    """Parse a field-templated .md into (header, {field: block_text}, footer).
    <!-- FIELD: x --> markers never reach the LLM — they're stripped here,
    only the text between them does."""
    if name not in _PROMPT_PARTS_CACHE:
        raw = _load_prompt(name)
        matches = list(_FIELD_BLOCK_RE.finditer(raw))
        if not matches:
            _PROMPT_PARTS_CACHE[name] = (raw, {}, "")
        else:
            blocks = {m.group(1): m.group(2).strip("\n") for m in matches}
            header = raw[: matches[0].start()].rstrip()
            footer = raw[matches[-1].end():].lstrip()
            _PROMPT_PARTS_CACHE[name] = (header, blocks, footer)
    return _PROMPT_PARTS_CACHE[name]


def _select_field_blocks(blocks: dict[str, str], gemini_fields: list[str]) -> list[str]:
    """Only the field instructions this run actually needs from Gemini —
    a field sourced from remain_cols for this run never gets its block
    (and token cost) included, so the prompt grows/shrinks automatically
    as stg_cols / remain_cols change between pipeline calls."""
    wanted = set(gemini_fields)
    return [
        block for key, block in blocks.items()
        if wanted & _FIELD_GROUPS.get(key, {key})
    ]

# =============================================================================
# 3. ENTITY NORMALIZER
# =============================================================================
# The alias-store + fuzzy-matching workflow that used to drive company_name
# normalization has been removed. company_name is now standardized directly
# by the LLM — see the company_name rules injected into batch_extract.md —
# so there's no more code-side fuzzy resolve() step, and nothing loads an
# alias store from disk on construction.
#
# `_key()` is kept for potential future company_name dedup work (the same
# alias+fuzzy approach in taxonomy.py would apply there too — company names
# are exactly the kind of free-text field prone to the same drift problem
# skills/industries used to have). `save()` is kept as a lightweight on-disk
# persistence helper, available if any future namespace still needs a simple
# alias store. Industry -> industry_category mapping now lives in
# taxonomy.py / GeminiJobExtractor._industry_category_hint instead.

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

        # Set per-call inside run() (stg_cols / remain_cols / extract_cols can
        # differ between calls), but declared here with safe defaults so
        # other methods can always reference self._gemini_fields etc. even
        # before run() has been called once.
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

        # ---- Skill / industry taxonomy: alias-aware, persisted as JSON ----
        # canonical_skills_path / canonical_industries_path now point at the
        # full taxonomy JSON (id -> {canonical, category, status, aliases}),
        # not a flat list of strings. Defaults to the files living next to
        # config.py so a fresh GeminiJobExtractor() "just works" without the
        # caller having to wire up paths explicitly.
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
    # Key / model rotation
    # -------------------------------------------------------------------
    def _switch_api_key(self):
        self._key_idx = (self._key_idx + 1) % len(self.api_keys)
        self.client = genai.Client(api_key=self.api_keys[self._key_idx])
        self.log.warning(f"Rotated to API Key #{self._key_idx + 1}")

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

    def _row_to_text(self, row: pd.Series) -> str:
        """Serialize a row as a plain-text block for the prompt.

        Only columns listed in self._extract_cols (the run's extract_cols
        argument) are shown to Gemini — this is what keeps the prompt short
        and focused, and is also what lets the platform-gate rule in
        batch_extract.md see a "platform: <value>" line per profile whenever
        the caller includes "platform" in extract_cols.
        """
        lines = []
        for col in self._extract_cols:
            if col not in row.index:
                continue
            val = row[col]
            if self._has_value(val):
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
                    model=model, contents=prompt, config=self.relevance_config,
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
                    self.log.warning("Relevance check — 429 rate limit, rotating key...")
                    self._switch_api_key()
                    time.sleep(2)
                elif is_5xx:
                    rotated = self._rotate_model()
                    if rotated:
                        self.log.warning(f"Relevance check — 503, rotated to: {self._model_label()}")
                    else:
                        wait_time = 5 * (2 ** attempt)
                        self.log.warning(f"Relevance check — full model cycle, waiting {wait_time}s...")
                        time.sleep(wait_time)
                        attempt += 1
                else:
                    self.log.error(f"Relevance check failed: {err[:100]} — defaulting all to True")
                    return fallback

        self.log.error("Relevance check max retries exceeded — defaulting all to True")
        return fallback

    # -------------------------------------------------------------------
    # Canonical matching — skills & industries
    # Resolution now happens in code (TaxonomyStore.resolve: exact alias ->
    # fuzzy match -> genuinely new), not by trusting the LLM to recall exact
    # canonical spelling out of a 500+ item list every batch. See taxonomy.py.
    # -------------------------------------------------------------------
    def _save_taxonomies(self):
        """Persist the skill/industry taxonomies if anything changed this
        batch — new terms, OR a fuzzy match that taught a new alias."""
        if self.skills.dirty:
            self.skills.save()
        if self.industries.dirty:
            self.industries.save()

    # -------------------------------------------------------------------
    # STEP 2 — Full extraction
    # -------------------------------------------------------------------
    def _build_batch_prompt(self, profiles: list[dict]) -> str:
        category_lines = "\n".join(f'  - "{cat}"' for cat in SKILL_CATEGORY_ENUM)
        industry_category_lines = "\n".join(f'  - "{cat}"' for cat in INDUSTRY_CATEGORY_ENUM)   # ← thêm
        city_enum_lines = ", ".join(f'"{c}"' for c in CITY_NAME_ENUM)
        blocks = "\n".join(f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles))
        canonical_skills_lines = ", ".join(f'"{s}"' for s in self.skills.canonical_names)
        canonical_industries_lines = ", ".join(f'"{i}"' for i in self.industries.canonical_names)
        keys_list = ", ".join(f'"{f}"' for f in self._gemini_fields)

        header, field_blocks, footer = _load_prompt_parts("batch_extract")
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
        """Hook for any future per-result post-processing.
        company_name no longer needs code-side normalization — the LLM
        standardizes it directly per the rules injected into batch_extract.md.
        """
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
                raw = response.text.strip()
                match = re.search(r"\[.*\]", raw, re.DOTALL)
                if not match:
                    raise ValueError("JSON array not found in response.")

                parsed = json.loads(match.group())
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

                    # ---- Skills: resolve each through the taxonomy (exact alias
                    # -> fuzzy -> new), instead of trusting the LLM's literal
                    # spelling. skill_category is made AUTHORITATIVE from the
                    # taxonomy once a skill has been seen before, so the same
                    # skill doesn't get classified differently call to call —
                    # only a brand-new skill takes this call's LLM guess (which
                    # then becomes the stored category going forward). ----
                    skills = clean.get("skills") or []
                    categories = clean.get("skill_category") or []
                    proficiencies_raw = clean.get("proficiency_level") or []

                    # Pad/truncate skill_category & proficiency_level to match
                    # skills BEFORE filtering, so each index still refers to the
                    # same original skill while we filter/resolve below.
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
                        # 1) Job-title / generic-buzzword denylist — drop entirely.
                        #    Never enters skills/skill_category/proficiency_level,
                        #    never touches the taxonomy.
                        if _is_denylisted_skill(raw_skill):
                            continue

                        # 2) "Domain Knowledge" là sentinel để count, không phải tên skill thật —
                        # ép cứng cả 2 phía về cùng giá trị, không qua fuzzy-resolve taxonomy,
                        # để không phụ thuộc việc LLM giữ 2 mảng (skills/skill_category) đồng bộ đúng.
                        if (
                            str(raw_skill).strip().lower() == "domain knowledge"
                            or str(llm_category).strip().lower() == "domain knowledge"
                        ):
                            resolved_skills.append("Domain Knowledge")
                            resolved_categories.append("Domain Knowledge")
                            resolved_proficiencies.append("Not mentioned")
                            continue

                        canonical, _is_new, _tier = self.skills.resolve(raw_skill, category_hint=llm_category)
                        self.skills.set_category(canonical, llm_category)  # backfill only if missing
                        stored_category = self.skills.category_of(canonical)
                        resolved_skills.append(canonical)
                        resolved_categories.append(stored_category or llm_category or "Uncategorized / Others")
                        resolved_proficiencies.append(llm_proficiency or "Not mentioned")

                    clean["skills"] = resolved_skills
                    clean["skill_category"] = resolved_categories
                    clean["proficiency_level"] = resolved_proficiencies

                    # ---- Industries: same resolve() pattern. No per-industry
                    # category comes from the LLM (only a flat `industries` list
                    # is requested), so a brand-new industry only gets a category
                    # if its name happens to match a known leaf in
                    # INDUSTRY_CATEGORY_MAP — otherwise it's left null for the
                    # periodic reconciliation pass / a human to fill in. ----
                    industries = clean.get("industries") or []
                    llm_industry_categories = clean.get("industry_category") or []
                    if len(llm_industry_categories) != len(industries):
                        llm_industry_categories = (
                            llm_industry_categories + [None] * len(industries)
                        )[:len(industries)]

                    resolved_industries, resolved_industry_categories = [], []
                    for raw_industry, llm_category in zip(industries, llm_industry_categories):
                        canonical, _is_new, _tier = self.industries.resolve(raw_industry, category_hint=llm_category)
                        self.industries.set_category(canonical, llm_category)  # backfill nếu chưa có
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

                return results

            except Exception as e:
                err = str(e)
                is_quota = "429" in err or "RESOURCE_EXHAUSTED" in err
                is_5xx = "500" in err or "503" in err or "INTERNAL" in err or "UNAVAILABLE" in err

                if is_quota:
                    self.log.warning("Rate limit (429) — rotating API key...")
                    self._switch_api_key()
                    time.sleep(2)

                elif is_5xx:
                    rotated = self._rotate_model()
                    if rotated:
                        self.log.warning(f"503/500 overload — rotated to model: {self._model_label()}")
                    else:
                        wait_time = 5 * (2 ** attempt)
                        self.log.warning(f"503/500 — full model cycle exhausted "
                                         f"(attempt {attempt + 1}/{self.max_retries}), waiting {wait_time}s...")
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

    # -------------------------------------------------------------------
    # Orchestration — resumable end-to-end run
    # -------------------------------------------------------------------
    # Columns that must contain lists (never NaN/None) for parquet to write cleanly.
    _ARRAY_COLS = ("skills", "skill_category", "proficiency_level", "industries", "industry_category")

    # Columns that must be numeric floats (nullable) — never bytes/mixed types.
    _NUMERIC_COLS = ("min_experience", "max_experience")
    # Columns that must be plain strings (nullable).
    _STRING_COLS = (
        "employment_type", "seniority_level", "education_level", "work_type",
        "is_salary_negotiable", "min_salary", "max_salary",
        "city_name", "region", "company_name",
        "keyword", "platform", "extracted_at", "error_log",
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
        remain_cols: list[str],
        extract_cols: list[str],
        stg_cols: Optional[list[str]] = None,
        input_json: Optional[str] = None,
        df: Optional[pd.DataFrame] = None,
    ) -> tuple[pd.DataFrame, int]:
        """End-to-end resumable run.

        stg_cols     — destination/warehouse schema. Every one of these
                        columns is guaranteed to exist in the returned /
                        saved DataFrame. Defaults to the module-level
                        STG_COLS (the staging-table schema).
        remain_cols  — source columns that are passed through as-is and are
                        NEVER written to by the AI extraction step.
        extract_cols — source columns shown to Gemini as context for
                        extraction. May overlap with remain_cols (e.g.
                        "platform", "job_description") — those overlapping
                        columns are used as context only; their *final*
                        values always come from the original/remain data,
                        never from the LLM result.
        """
        stg_cols = list(stg_cols) if stg_cols else list(STG_COLS)
        remain_cols = list(remain_cols)
        extract_cols = list(extract_cols)

        overlap_cols = sorted(set(remain_cols) & set(extract_cols))
        if overlap_cols:
            self.log.debug(
                f"remain_cols ∩ extract_cols = {overlap_cols} "
                f"(sent to Gemini as context only; final values always taken from the source data)"
            )

        # These drive _row_to_text / process_batch / the resume check for the
        # rest of this run.
        self._stg_cols = stg_cols
        self._remain_cols = remain_cols
        self._extract_cols = extract_cols
        self._gemini_fields = compute_gemini_fields(stg_cols, remain_cols)

        # 1. Load input
        is_resuming = os.path.exists(output_parquet)
        if is_resuming:
            df = pd.read_parquet(output_parquet)
            self.log.info(f"Found existing checkpoint at {output_parquet}. Resuming pipeline...")
            # Self-heal checkpoints written before is_data_relevant/is_job_relevant
            # were excluded from _STRING_COLS: force them back to plain object
            # dtype so direct df.at[idx, col] = True/False assignments below
            # don't hit a strict pandas/pyarrow string-dtype TypeError.
            for col in ("is_data_relevant", "is_job_relevant"):
                if col in df.columns:
                    if df[col].dtype != object:
                        df[col] = df[col].astype(object)
                    # Old checkpoints may have "True"/"False" as literal
                    # strings (from before this fix) — restore real bools.
                    df[col] = df[col].map(lambda v: {"True": True, "False": False}.get(v, v))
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

            # Notice: stg_cols columns the source data doesn't already have.
            # This is informational only (which columns are physically absent
            # from df) — it is NOT the same as "what Gemini will be asked to
            # extract". That is self._gemini_fields (stg_cols minus remain_cols
            # minus the static code/derived set), computed above regardless of
            # whether a column already exists in df with a placeholder value.
            missing_cols = sorted(set(stg_cols) - set(df.columns))
            self.log.info(f"Columns not yet present in source data: {missing_cols}")
            self.log.info(f"Gemini will be asked to extract: {self._gemini_fields}")

            for col in remain_cols:
                if col not in df.columns:
                    raise ValueError(f"remain_cols column '{col}' not found in input data.")
            for col in extract_cols:
                if col not in df.columns:
                    raise ValueError(f"extract_cols column '{col}' not found in input data.")

            # 1b. Split off remain_cols, then re-attach them untouched. Any
            # column also present in extract_cols (the overlap) is restored
            # to its original value right here, before extraction ever
            # starts, so it can never end up holding an LLM-derived value —
            # this is also what makes every checkpoint saved during the loop
            # below self-contained (remain_cols are never dropped mid-run).
            df_remain = df[remain_cols].copy()
            df = df[extract_cols].copy()
            for col in remain_cols:
                df[col] = df_remain[col]

        # 2. Ensure all stg_cols + helper columns exist (create missing ones as None).
        for f in list(stg_cols) + HELPER_COLS:
            if f not in df.columns:
                df[f] = None

        # 3. Set code-only fields
        if "platform" in df.columns:
            for idx in df.index:
                if not self._has_value(df.at[idx, "platform"]):
                    df.at[idx, "platform"] = self.platform

        # 4. Determine rows to process
        # if is_resuming:
        #     todo_indices = df.index[df["error_log"].notna()].tolist()
        # else:
        #     processed_mask = df[self._gemini_fields].notna().all(axis=1) & df["error_log"].isna()
        #     todo_indices = df.index[~processed_mask].tolist()
        skipped_irrelevant = df["is_data_relevant"] == False
        fully_processed = df["extracted_at"].notna() & df["error_log"].isna()
        todo_indices = df.index[~(skipped_irrelevant | fully_processed)].tolist()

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

            # 8. Save checkpoint (always self-contained: remain_cols were
            # re-attached in step 1b above, so every checkpoint already has
            # the full final schema, not just the extraction-target columns).
            self._save(df, output_parquet)
            self.log.debug(f"Saved checkpoint to {output_parquet}")

            time.sleep(self.request_delay)

        elapsed = datetime.now() - start_time
        self.log.info(f"Done! Total time: {elapsed}")

        errors = df["error_log"].notna().sum()
        if errors > 0:
            self.log.warning(f"{errors} rows failed. Run again to auto-retry them.")
        else:
            self.log.info("100% complete! Data is ready.")

        status = 1 if errors == 0 else 0
        df = self._reorder_and_save(df, stg_cols, output_parquet)
        return df, status

    @staticmethod
    def _reorder_and_save(df: pd.DataFrame, stg_cols: list[str], output_parquet: str) -> pd.DataFrame:
        """Put stg_cols first (in schema order), keep any extra/helper
        columns (is_data_relevant, error_log, ...) after them, then save."""
        ordered = [c for c in stg_cols if c in df.columns] + [c for c in df.columns if c not in stg_cols]
        df = df[ordered]
        GeminiJobExtractor._save(df, output_parquet)
        return df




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
#         remain_cols=["title", "job_url", "posted_date", "due_date", "benefits"],
#         extract_cols=["job_description", "platform", "city_name"],
#     )