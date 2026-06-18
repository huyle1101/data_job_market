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
# 1. SKILL TAXONOMY
# =============================================================================

SKILL_CATEGORY_TO_GROUP: dict[str, str] = {
    "Programming Language":               "Core Data Technical",
    "Database & Storage":                 "Core Data Technical",
    "Data Integration & Orchestration":   "Core Data Technical",
    "BI And Visualization":               "Core Data Technical",
    "Data Storytelling":                  "Core Data Technical",
    "Machine Learning, AI & Data Science": "Advanced Analytics & Infrastructure",
    "Mathematics & Statistics":            "Advanced Analytics & Infrastructure",
    "Software Engineering Principles":     "Advanced Analytics & Infrastructure",
    "Cloud Platform":                      "Advanced Analytics & Infrastructure",
    "DevOps & SysAdmin":                   "Advanced Analytics & Infrastructure",
    "Data Governance & Management":        "Business & Governance",
    "Domain Knowledge":                    "Business & Governance",
    "Soft Skill":                          "Human Skills",
    "Foreign Language":                    "Human Skills",
    "Uncategorized / Others":              "Others",
}
SKILL_CATEGORY_ENUM: list[str] = list(SKILL_CATEGORY_TO_GROUP.keys())
SKILL_GROUP_ENUM: list[str] = [
    "Core Data Technical", "Advanced Analytics & Infrastructure",
    "Business & Governance", "Human Skills", "Others",
]


# =============================================================================
# 2. OUTPUT SCHEMA
# =============================================================================

# Columns handled entirely by code — never sent to Gemini.
CODE_ONLY_FIELDS: list[str] = [
    "extracted_at", "platform",
]

# All columns Gemini is asked to extract.
# NOTE: job_description is intentionally excluded — it comes directly from the
# source row and is NOT asked back from Gemini (avoids truncation issues).
GEMINI_FIELDS: list[str] = [
    "is_data_relevant",
    "external_id", "job_url", "title", "benefits",
    "employment_type", "seniority_level", "education_level", "work_type",
    "raw_posted_date", "raw_due_date",
    "raw_min_salary", "raw_max_salary", "raw_is_salary_negotiable",
    "raw_min_experience", "raw_max_experience",
    "city_name", "region", "company_name", "company_logo_url",
    "raw_industries", "raw_skills", "skill_category", "skill_group",
    "keyword",
]

# Final column order for the output DataFrame / Parquet.
ALL_OUTPUT_FIELDS: list[str] = [
    "is_data_relevant", "is_job_relevant",
    "extracted_at", "platform", "keyword",
    "external_id", "job_url",
    "title", "job_description", "benefits",
    "employment_type", "seniority_level", "education_level", "work_type",
    "raw_posted_date", "raw_due_date",
    "raw_min_salary", "raw_max_salary", "raw_is_salary_negotiable",
    "raw_min_experience", "raw_max_experience",
    "city_name", "region", "company_name", "company_logo_url",
    "raw_industries", "raw_skills", "skill_category", "skill_group",
    "error_log",
]

# Fields that Gemini must extract (skill_group derived in code, not asked from Gemini).
EXTRACT_ONLY: list[str] = [f for f in GEMINI_FIELDS if f not in CODE_ONLY_FIELDS + ["skill_group"]]


# =============================================================================
# 3. ENTITY NORMALIZER
# =============================================================================

class EntityNormalizer:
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
        self.normalizer = EntityNormalizer(alias_store_path) if normalize_entities else None
        self.check_job_relevance = check_job_relevance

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
            "is_job_relevant", "error_log", "skill_group",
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
        blocks = []
        for i, p in enumerate(profiles):
            blocks.append(
                f"=== PROFILE_{i} ===\n"
                f"{p['raw_text']}"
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
      Architect, Data Warehouse, Business Intelligence, AI/ML roles with heavy data work.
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
            blocks.append(f"=== PROFILE_{i} ===\n{p['raw_text']}")

        return f"""You are a Data Engineer populating a job-postings Data Warehouse.
Below are {len(profiles)} raw job postings separated by "=== PROFILE_N ===".
Each profile contains all available columns from the source data as key: value pairs.

Extract and return EXACTLY ONE JSON array of {len(profiles)} objects.
Each object MUST have these keys:

- is_data_relevant (boolean): true if the role's PRIMARY function is data-focused.
  TRUE: Data Engineer, Data Analyst, Data Scientist, BI Developer, ETL Developer,
  Analytics Engineer, ML Engineer, DBA, Data Architect, Data Platform, Data Warehouse,
  Business Intelligence, AI/ML roles with heavy data work.
  FALSE: Backend Developer, Frontend Developer, DevOps, QA, Marketing, Sales,
  Product Manager, HR, Finance — even if they occasionally use data tools.
  When in doubt, lean FALSE.

- external_id (string or null): unique identifier for this job posting.
- job_url (string or null): direct URL to the job posting.

- title (string or null): job title, in the original language.
- benefits (string or null): benefits/perks text, in the original language.

- employment_type (string or null): one of "Full-time", "Part-time", "Contract",
  "Internship", "Freelance".
- seniority_level (string or null): one of "Intern", "Entry Level", "Junior",
  "Mid Level", "Senior", "Lead", "Manager", "Director", "Executive".
- education_level (string or null): one of "High School", "Associate Degree",
  "Bachelor's Degree", "Master's Degree", "Doctorate", "Not Required".
- work_type (string or null): one of "On-site", "Remote", "Hybrid".
  Default to "On-site" if unclear.

- raw_posted_date (string or null): posting date as a clean string.
- raw_due_date (string or null): application deadline as a clean string.

- raw_min_salary (string or null): minimum salary converted to VND, digits only
  (e.g. "12000000"). Convert shorthand like "12 Tr" / "12tr" -> "12000000".
  If it cannot be meaningfully converted to VND, return the cleaned original text.
- raw_max_salary (string or null): maximum salary, same rule as raw_min_salary.
- raw_is_salary_negotiable (boolean): true if salary text says "Cạnh tranh" /
  "Thỏa thuận" / "Negotiable".
- raw_min_experience (string or null): minimum years of experience required, digits only.
- raw_max_experience (string or null): maximum years of experience required, digits only.

- city_name (string or null): MUST be EXACTLY ONE of these 34 values:
  {city_enum_lines}
  Map old/merged province names and major cities to the correct new province.
  Return null if you cannot determine which of the 34 it is.
- region (string or null): one of "Northern Vietnam", "Central Vietnam",
  "Southern Vietnam", inferred from city_name.

- company_name (string or null): official company name, cleaned of marketing fluff.
  Use ONE consistent spelling for the same company across all profiles in this batch.
- company_logo_url (string or null): URL of the company logo image.

- raw_industries (array of strings): standardized English industry names
  (e.g. "Information Technology", "Banking & Finance", "E-commerce").
  One canonical English term per industry. Return [] if none found.

- raw_skills (array of strings): ALL skills mentioned (tools, languages, frameworks,
  soft skills, certifications). Use the canonical English term for each skill
  (e.g. always "Python", never "python" / "Python3"). Return [] if none found.
- skill_category (array of strings, SAME LENGTH and ORDER as raw_skills): classify
  each skill into EXACTLY ONE of:
{category_lines}
  Use "Uncategorized / Others" only if nothing else fits.

- keyword (string or null): classify the role into EXACTLY ONE of:
  "DATA_ANALYTICS", "BUSINESS_INTELLIGENCE", "DATA_ENGINEERING", "DATA_ARCHITECT",
  "DATA_SCIENCE", "MACHINE_LEARNING", "MLOPS", "AI_SPECIALIST".

Rules:
- If data is missing for a field, use null (or [] for arrays).
- Do NOT output markdown blocks (no ```json), just the raw JSON array.
- Order of objects must match PROFILE_0, PROFILE_1, etc.

{''.join(chr(10) + b for b in blocks)}
"""

    def _normalize_result(self, result: dict) -> dict:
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
                    clean["error_log"] = None

                    # Keep raw_skills / skill_category aligned 1:1
                    skills = clean.get("raw_skills") or []
                    categories = clean.get("skill_category") or []
                    if len(categories) != len(skills):
                        categories = (categories + ["Uncategorized / Others"] * len(skills))[:len(skills)]
                        clean["skill_category"] = categories

                    # Derive skill_group from skill_category
                    clean["skill_group"] = [
                        SKILL_CATEGORY_TO_GROUP.get(c, "Others") for c in categories
                    ]

                    # Force city_name into the closed 34-province enum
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
    def _save(df: pd.DataFrame, output_parquet: str):
        out_dir = os.path.dirname(output_parquet)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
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