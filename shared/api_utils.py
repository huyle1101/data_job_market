import os
import re
import json
import time
import logging
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional # a: Optional[str] -> var a can have type string or None
import pandas as pd
from google import genai
from google.genai import types
from shared.taxonomy import TaxonomyStore
from shared.log_utils import setup_process_log
from dotenv import load_dotenv
import random
load_dotenv()

_logger = logging.getLogger(__name__)



shared_dir = Path(__file__).resolve().parent

# helper cols are always present in df but never sent to gemini
helper_cols = ["is_job_relevant", "is_data_relevant", "is_processed", "error_log", "extracted_at"]

prompt_cache: dict[str, str] = {}
prompt_parts_cache: dict[str, tuple[str, dict[str, str], str]] = {}
field_block_re = re.compile(r"<!--\s*FIELD:\s*(\w+)\s*-->(.*?)<!--\s*/FIELD\s*-->", re.DOTALL)

# fields that must always be requested together (linked columns)
field_groups: dict[str, set[str]] = {
    "skills": {"skills", "skill_category", "proficiency_level"},
    "industries": {"industries", "industry_category"},
}

skill_category_enum = [
    "Programming Language", "Database & Storage", "Data Integration & Orchestration",
    "BI And Visualization", "Data Storytelling", "Machine Learning, AI & Data Science",
    "Mathematics & Statistics", "Software Engineering Principles", "Cloud Platform",
    "DevOps & SysAdmin", "Data Governance & Management", "Domain Knowledge",
    "Soft Skill", "Foreign Language", "Uncategorized / Others",
]

industry_category_enum = [
    "Information Technology & Telecommunications", "Finance & Banking",
    "Retail & Consumer Goods", "Healthcare & Life Sciences",
    "Manufacturing & Production", "Logistics & Supply Chain",
    "Education & Training", "Real Estate & Construction",
    "Media, Entertainment & Marketing", "Business Services & Consulting",
    "Energy, Resources & Utilities", "Hospitality, Travel & Tourism",
]

city_name_enum = [
    "Hanoi", "Hue", "Lai Chau", "Dien Bien", "Son La", "Lang Son", "Quang Ninh",
    "Thanh Hoa", "Nghe An", "Ha Tinh", "Cao Bang", "Tuyen Quang", "Lao Cai",
    "Thai Nguyen", "Phu Tho", "Bac Ninh", "Hung Yen", "Hai Phong", "Ninh Binh",
    "Quang Tri", "Da Nang", "Quang Ngai", "Gia Lai", "Khanh Hoa", "Lam Dong",
    "Dak Lak", "Ho Chi Minh City", "Dong Nai", "Tay Ninh", "Can Tho", "Vinh Long",
    "Dong Thap", "Ca Mau", "An Giang",
]

# full set of staging-table columns.
# The output parquet is always normalized to contain every column here.
# Any staging column not listed in untouch/context/fill_null is treated as
# to_extract and will be requested from Gemini.
stg_cols = [
    "platform", "keyword", "external_id", "job_url", "title",
    "job_description", "benefits",
    "employment_type", "seniority_level", "education_level", "work_type",
    "posted_date_key", "due_date_key",
    "min_salary", "max_salary", "is_salary_negotiable",
    "salary_currency", "salary_unit_text",
    "min_experience", "max_experience",
    "city_name", "company_name", "company_logo_url",
    "industries", "industry_category",
    "skills", "skill_category", "proficiency_level",
]


def load_prompt(name: str) -> str:
    if name not in prompt_cache:
        path = shared_dir / f"{name}.md"
        try:
            prompt_cache[name] = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            _logger.error(f"prompt file not found: {path}", exc_info=True)
            return ""
        except OSError:
            _logger.error(f"failed to read prompt file '{path}'", exc_info=True)
            return ""
    return prompt_cache[name]

# name is either batch_extract or relevance_prompt
def load_prompt_parts(name: str) -> tuple[str, dict[str, str], str]:
    """parse a field-templated .md into (header, {field: block_text}, footer).
    <!-- FIELD: x --> markers are stripped here and never reach the llm —
    only the text between them does.
    """
    if name not in prompt_parts_cache:
        raw = load_prompt(name)
        try:
            matches = list(field_block_re.finditer(raw))
            if not matches:
                prompt_parts_cache[name] = (raw, {}, "")
            else:
                blocks = {m.group(1): m.group(2).strip("\n") for m in matches}
                header = raw[: matches[0].start()].rstrip()
                footer = raw[matches[-1].end():].lstrip()
                prompt_parts_cache[name] = (header, blocks, footer)
        except Exception:
            _logger.error(f"failed to parse prompt template '{name}'", exc_info=True)
            prompt_parts_cache[name] = (raw, {}, "")
    return prompt_parts_cache[name]


def select_field_blocks(blocks: dict[str, str], gemini_fields: list[str]) -> list[str]:
    """only include field instruction blocks that this run actually needs.
    linked fields (skills/skill_category/proficiency_level) are always
    requested together via field_groups.
    """
    wanted = set(gemini_fields)
    return [
        block for key, block in blocks.items()
        if wanted & field_groups.get(key, {key})
    ]


class GeminiJobExtractor:
    def __init__(
        self,
        df: pd.DataFrame,
        output_parquet: str,
        config: dict,
        api_key_list,
        model_list,
        batch_size: int = 5,
        relevance_batch_size: int = 5,
        max_retries: int = 10,
        request_delay: float = 2.0,
        canonical_skills_path: Optional[str] = None,
        canonical_industries_path: Optional[str] = None,
    ):
        """
        config structure:
            {
                "untouch":   ["external_id", "job_url"],   # never sent to gemini
                "context":   ["title", "job_description"], # gemini reads, never modifies
                "fill_null": ["skills", "employment_type"] # gemini fills if null exists
            }

        fill_null columns are checked once against the full df before run():
        - if a column has no nulls at all → treated as untouch (skip gemini)
        - if any null exists             → gemini is asked to fill it

        example — df has 100 rows, employment_type is fully populated:
            fill_null: ["skills", "employment_type"]
            → after check: gemini_fields = ["skills", ...]  (employment_type promoted to untouch)
        """
        if df.empty:
            try:
                raise ValueError("input df is empty.")
            except ValueError:
                _logger.error("input df is empty.", exc_info=True)
                raise

        self.df = df.copy()
        self.output_parquet = output_parquet
        self.config = config

        # Normalize the working dataframe immediately so downstream code can
        # safely assign any staging field without KeyError.
        self.schema_added_cols = self.add_missing_columns(self.df, stg_cols)

        if "platform" not in self.df.columns:
            try:
                raise ValueError("input df must contain a 'platform' column.")
            except ValueError:
                _logger.error("input df must contain a 'platform' column.", exc_info=True)
                raise
        self.platform = str(self.df.iloc[0]["platform"])
        self.log = setup_process_log(self.platform.lower())

        # api keys and models — rotation happens across both dimensions
        self.api_key_list = api_key_list
        self.model_list = model_list
        random.shuffle(self.api_key_list)
        random.shuffle(self.model_list)
        if not self.api_key_list:
            try:
                raise ValueError("no valid api keys provided.")
            except ValueError:
                self.log.error("no valid api keys provided.", exc_info=True)
                raise
        if not self.model_list:
            try:
                raise ValueError("no valid models provided.")
            except ValueError:
                self.log.error("no valid models provided.", exc_info=True)
                raise

        self.key_idx = 0
        self.model_idx = 0
        self.client = genai.Client(api_key=self.api_key_list[0])

        self.batch_size = batch_size
        self.relevance_batch_size = relevance_batch_size
        self.max_retries = max_retries
        self.request_delay = request_delay

        # check_job_relevance only applies to facebook — other platforms are
        # assumed to be structured job boards where every post is a real job ad
        self.check_job_relevance = self.platform.lower() == "facebook"

        self.relevance_config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json", # force genai to return JSON
            thinking_config=types.ThinkingConfig(thinking_budget=2048),
        )
        self.extract_config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=1024),
        )

        # taxonomy stores for skill and industry resolution
        self.skills = TaxonomyStore(
            path=canonical_skills_path or str(shared_dir / "skills_taxonomy.json")
        )
        self.industries = TaxonomyStore(
            path=canonical_industries_path or str(shared_dir / "industries_taxonomy.json")
        )

        if self.schema_added_cols:
            self.log.info(f"Added missing stg cols with None: {self.schema_added_cols}")

        # cols in stg_cols not covered by untouch/context/fill_null in config
        # are real extraction targets, not just a warning.
        self.to_extract = self.resolve_to_extract()

        # fill_null cols are extracted only if at least one row is null.
        self.fill_null_fields = self.resolve_gemini_fields()

        # Gemini should handle both: missing/unclassified target cols + fill_null cols.
        # Linked arrays such as skills/category/proficiency are expanded together.
        self.gemini_fields = self.resolve_requested_fields()

        self.log.info(
            f"Platform={self.platform} | check_job_relevance={self.check_job_relevance} | "
            f"{len(self.api_key_list)} key(s) | models={self.model_list}"
        )
        self.log.info(f"Fill_null_fields needing gemini: {self.fill_null_fields}")
        self.log.info(f"to_extract columns: {self.to_extract}")
        self.log.info(f"Gemini will request: {self.gemini_fields}")



    @staticmethod
    def add_missing_columns(df: pd.DataFrame, cols: list[str]) -> list[str]:
        """Ensure df has every column in cols.

        Returns the columns that were added. Existing columns and values are
        preserved; missing columns are initialized with None.
        """
        missing = [col for col in cols if col not in df.columns]
        for col in missing:
            df[col] = None
        return missing

    @staticmethod
    def ordered_stg_fields(fields) -> list[str]:
        """Return fields in stg_cols order, with any non-stg fields appended."""
        field_set = set(fields)
        ordered = [col for col in stg_cols if col in field_set]
        ordered += [col for col in fields if col not in set(stg_cols) and col not in ordered]
        return ordered

    @staticmethod
    def expand_linked_fields(fields: list[str]) -> list[str]:
        """Request linked/parallel columns together.

        Example: if skills is requested, skill_category and proficiency_level
        are requested too so the arrays remain aligned.
        """
        expanded = set(fields)
        for group in field_groups.values():
            if expanded & group:
                expanded |= group
        return GeminiJobExtractor.ordered_stg_fields(expanded)

    def normalize_output_schema(self, df: pd.DataFrame) -> pd.DataFrame:
        """Guarantee output contains the full staging schema and helper cols.

        Keeps any extra source columns, but places stg_cols first, then helper
        cols, then the remaining columns.
        """
        self.add_missing_columns(df, stg_cols + helper_cols)
        preferred = stg_cols + helper_cols
        preferred_set = set(preferred)
        extras = [col for col in df.columns if col not in preferred_set]
        return df[preferred + extras]

    @staticmethod
    def unpack_taxonomy_resolve(resolve_result, fallback_category=None):
        """Normalize TaxonomyStore.resolve output to (canonical, category).

        TaxonomyStore.resolve() returns (canonical_name, is_new, match_tier) —
        a 3-tuple where index [1] is a bool (is_new), NOT a category string.
        Category must always come from fallback_category (the hint passed by
        the caller), or from a dict-shaped result that explicitly carries it.

        Some TaxonomyStore implementations may return extra metadata such as
        match type or is_new; the extractor only needs canonical + category.
        """
        if isinstance(resolve_result, dict):
            canonical = (
                resolve_result.get("canonical")
                or resolve_result.get("canonical_name")
                or resolve_result.get("name")
            )
            category = (
                resolve_result.get("category")
                or resolve_result.get("resolved_cat")
                or resolve_result.get("resolved_category")
                or fallback_category
            )
            return canonical, category

        if isinstance(resolve_result, (tuple, list)):
            # resolve() signature: (canonical_name, is_new: bool, match_tier: str)
            # index [1] is a bool — never treat it as a category string.
            canonical = resolve_result[0] if len(resolve_result) >= 1 else None
            return canonical, fallback_category

        return resolve_result, fallback_category

    def resolve_gemini_fields(self) -> list[str]:
        """check fill_null cols against the full df once.
        cols with no nulls are silently promoted to untouch.

        example:
            fill_null = ["skills", "employment_type", "salary"]
            df["employment_type"].isna().any() == False
            → gemini_fields = ["skills", "salary"]  (employment_type skipped)
        """
        fields = []
        for col in self.config.get("fill_null", []):
            if col not in self.df.columns:
                self.log.warning(f"fill_null col '{col}' not found in df, skipping.")
                continue
            if self.df[col].isna().any():
                fields.append(col)
            else:
                self.log.info(f"'{col}' has no nulls — treated as untouch, skipping gemini.")
        return fields

    def resolve_to_extract(self) -> list[str]:
        """stg cols not explicitly classified in config.

        These are target columns that the raw df does not own directly, so they
        are requested from Gemini.

        to_extract = stg_cols - (untouch | context | fill_null)
        """
        untouch = set(self.config.get("untouch", []))
        context = set(self.config.get("context", []))
        fill_null = set(self.config.get("fill_null", []))
        return self.ordered_stg_fields(set(stg_cols) - (untouch | context | fill_null))

    def resolve_requested_fields(self) -> list[str]:
        """Final list of fields Gemini must return for this run.

        Includes:
        - to_extract: staging cols not sourced directly from raw/config
        - fill_null_fields: existing cols with at least one null

        Then expands linked field groups and keeps stg_cols ordering.
        """
        requested = self.ordered_stg_fields(set(self.to_extract) | set(self.fill_null_fields))
        return self.expand_linked_fields(requested)

    # key/model rotation logic
    def current_model(self) -> str:
        return self.model_list[self.model_idx]

    def model_label(self) -> str:
        return f"{self.current_model()} [{self.model_idx + 1}/{len(self.model_list)}]"

    def rotate(self) -> bool:
        """rotate to next model in current key first.
        if all models exhausted → switch to next key and reset model to 0.
        if all keys exhausted → return False (caller should sleep 65s).

        rotation order example with 2 keys and 3 models each:
            key0/model0 → key0/model1 → key0/model2
            → key1/model0 → key1/model1 → key1/model2
            → all exhausted → return False → caller sleeps 65s, resets
        """
        next_model = self.model_idx + 1

        if next_model < len(self.model_list):
            # still models left in current key
            self.model_idx = next_model
            self.log.warning(f"Rotated to model: {self.model_label()}")
            return True

        # all models exhausted for current key — try next key
        next_key = self.key_idx + 1
        if next_key < len(self.api_key_list):
            self.key_idx = next_key
            self.model_idx = 0
            self.client = genai.Client(api_key=self.api_key_list[self.key_idx])
            self.log.warning(
                f"Rotated to key #{self.key_idx + 1}, reset to model: {self.model_label()}"
            )
            return True

        # all keys and models exhausted
        return False

    # if faced with 5xx errors -> sleep and rotate to the next key, reset model index
    # if the error still persists with the new key, then exponential wait and rotate + reset model
    def handle_error(self, err: str, attempt: int) -> int:
        """decide rotation strategy based on error type.
        returns updated attempt count.

        - 429 / quota exhausted → rotate key/model immediately, short sleep
        - 5xx / unavailable     → sleep first (exponential backoff, capped at 60s),
                                then rotate to next key + reset model
        - other errors          → non-retryable, force exit
        """
        is_quota = "429" in err or "RESOURCE_EXHAUSTED" in err
        is_server = any(x in err for x in ["500", "503", "INTERNAL", "UNAVAILABLE"])

        if is_quota:
            rotated = self.rotate()
            if rotated:
                time.sleep(2)
                return attempt  # don't increment — retry with new key/model
            else:
                self.log.warning("All keys and models exhausted — sleeping 65s then resetting.")
                time.sleep(65)
                self.key_idx = 0
                self.model_idx = 0
                self.client = genai.Client(api_key=self.api_key_list[0])
                return attempt + 1

        if is_server:
            base_wait = 5 * (2 ** attempt)
            jitter = random.uniform(0, base_wait * 0.2)
            wait_time = base_wait + jitter
            self.log.warning(
                f"5xx error (attempt {attempt + 1}/{self.max_retries}) — "
                f"sleeping {wait_time:.1f}s, retrying same key..."
            )
            time.sleep(wait_time)
            return attempt + 1

        # other errors (e.g. response.text is None, safety block, unexpected API shape)
        # — not retryable by rotating keys; log and let caller return fallback
        self.log.error(f"Non-retryable error: {err[:150]}", exc_info=True)
        return self.max_retries  # force exit from retry loop

    # check for checkpoint
    def has_checkpoint(self) -> bool:
        try:
            if os.path.exists(self.output_parquet):
                self.log.info(f"Found checkpoint at {self.output_parquet}.")
                return True
        except OSError as e:
            self.log.warning(f"Could not check checkpoint path '{self.output_parquet}': {e} — starting fresh.")
        self.log.info("No checkpoint found, starting fresh.")
        return False

    def save(self, df: pd.DataFrame):
        try:
            self.normalize_output_schema(df).to_parquet(self.output_parquet, index=False)
        except Exception:
            self.log.error(f"Failed to save checkpoint to '{self.output_parquet}'", exc_info=True)
            raise

    # convert a df row to text as input
    
    @staticmethod
    def has_value(val) -> bool:
        """return false for None, NaN, empty string, or empty list."""
        if val is None:
            return False
        try:
            if pd.isna(val):
                return False
        except (TypeError, ValueError):
            pass
        return str(val).strip() not in ("", "[]")

    def row_to_text(self, row: pd.Series) -> str:
        """serialize a row to plain text for the prompt.
        only context cols + gemini_fields are included — untouch cols are
        never shown to gemini.

        example output:
            title: Data Engineer
            job_description: We are looking for a data engineer...
            platform: linkedin
        """
        try:
            visible_cols = self.config.get("context", []) + self.gemini_fields
            lines = [
                f"{col}: {row[col]}"
                for col in visible_cols
                if col in row.index and self.has_value(row[col])
            ]
            return "\n".join(lines) if lines else "(no data)"
        except Exception as e:
            self.log.warning(f"row_to_text failed for row (index={getattr(row, 'name', '?')}): {e} — using fallback.")
            return "(no data)"

    def build_profiles(self, chunk_idx: list, df: pd.DataFrame) -> list[dict]:
        """build a list of profile dicts for a chunk of row indices.

        each profile: {"idx": <df index>, "raw_text": <serialized row>}
        idx is preserved so results can be mapped back to the correct df row
        after gemini responds.
        """
        profiles = []
        for idx in chunk_idx:
            try:
                raw_text = self.row_to_text(df.loc[idx])
            except KeyError:
                self.log.warning(f"build_profiles: index {idx} not found in df — skipping.")
                continue
            except Exception as e:
                self.log.warning(f"build_profiles: failed to serialize row {idx}: {e} — using fallback.")
                raw_text = "(no data)"
            profiles.append({"idx": idx, "raw_text": raw_text})
        return profiles

    # step 1: relevance check

    def build_relevance_prompt(self, profiles: list[dict]) -> str:
        """build the relevance check prompt.
        is_job_relevance key and rules are only injected when platform=facebook,
        since other platforms are structured job boards by definition.
        """
        profile_blocks = "\n".join(
            f"=== PROFILE_{i} ===\n{p['raw_text']}"
            for i, p in enumerate(profiles)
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
    opinions, course/webinar/scholarship promotions, comment-style chit-chat,
    someone asking to be referred, or anything that is not a direct hiring announcement.
    when in doubt, lean FALSE.
            """

        return (
            load_prompt("relevance_prompt")
            .replace("{n}", str(len(profiles)))
            .replace("{job_relevance_key}", job_relevance_key)
            .replace("{job_relevance_rules}", job_relevance_rules)
            .replace("{profiles}", profile_blocks)
        )

    def check_relevance_batch(self, profiles: list[dict]) -> list[dict]:
        """call gemini to check relevance for a batch of profiles.
        returns list of {"is_data_relevant": bool, "is_job_relevant": bool}.
        on unrecoverable error, defaults all to False (safe fallback — extraction
        will still run and produce error_log if data is truly bad).
        """
        fallback = [{"is_data_relevant": False, "is_job_relevant": False} for _ in profiles]
        prompt = self.build_relevance_prompt(profiles)
        attempt = 0

        while attempt < self.max_retries:
            try:
                response = self.client.models.generate_content(
                    model=self.current_model(),
                    contents=prompt,
                    config=self.relevance_config,
                )
            except Exception as e:
                attempt = self.handle_error(str(e), attempt)
                continue

            try:
                if response.text is None:
                    raise ValueError("relevance response.text is None (empty or blocked response).")
                raw = response.text.strip()
                match = re.search(r"\[.*\]", raw, re.DOTALL)
                if not match:
                    raise ValueError("no json array found in relevance response.")
                parsed = json.loads(match.group())
                if len(parsed) != len(profiles):
                    raise ValueError(f"expected {len(profiles)} items, got {len(parsed)}.")
                return [
                    {
                        "is_data_relevant": bool(item.get("is_data_relevant", False)),
                        "is_job_relevant": (
                            bool(item.get("is_job_relevant", False))
                            if self.check_job_relevance else True
                        ),
                    }
                    for item in parsed
                ]
            except Exception as e:
                self.log.error(f"Failed to parse relevance response (attempt {attempt + 1}/{self.max_retries}): {e}", exc_info=True)
                attempt += 1

        self.log.error("Relevance check max retries exceeded — defaulting all to False.")
        return fallback

    # step 2: full_extraction

    def build_extract_prompt(self, profiles: list[dict]) -> str:
        """build the full extraction prompt using field blocks from batch_extract.md.
        only field blocks for gemini_fields are included — unneeded blocks are
        stripped so the prompt doesn't grow unnecessarily.
        """
        try:
            category_lines = "\n".join(f'  - "{c}"' for c in skill_category_enum)
            industry_category_lines = "\n".join(f'  - "{c}"' for c in industry_category_enum)
            city_enum_lines = ", ".join(f'"{c}"' for c in city_name_enum)
            canonical_skills_lines = ", ".join(f'"{s}"' for s in self.skills.canonical_names)
            canonical_industries_lines = ", ".join(f'"{i}"' for i in self.industries.canonical_names)
            keys_list = ", ".join(f'"{f}"' for f in self.gemini_fields)
            profile_blocks = "\n".join(
                f"=== PROFILE_{i} ===\n{p['raw_text']}"
                for i, p in enumerate(profiles)
            )

            header, field_blocks, footer = load_prompt_parts("batch_extract")
            body = "\n\n".join(select_field_blocks(field_blocks, self.gemini_fields))
            template = "\n\n".join([header, body, footer])

            return (
                template
                .replace("{n}", str(len(profiles)))
                .replace("{keys_list}", keys_list)
                .replace("{category_lines}", category_lines)
                .replace("{industry_category_lines}", industry_category_lines)
                .replace("{city_enum_lines}", city_enum_lines)
                .replace("{canonical_skills_lines}", canonical_skills_lines)
                .replace("{canonical_industries_lines}", canonical_industries_lines)
                .replace("{profiles}", profile_blocks)
            )
        except Exception:
            self.log.error("failed to build extraction prompt", exc_info=True)
            return ""

    def process_batch(self, profiles: list[dict]) -> list[dict]:
        """call gemini to extract fields for a batch of profiles.
        returns list of dicts with gemini_fields as keys.
        on failure, returns empty dicts with error_log set.
        """
        empty = lambda: {f: None for f in self.gemini_fields}
        fallback = [{**empty(), "error_log": "max retries exceeded"} for _ in profiles]
        prompt = self.build_extract_prompt(profiles)
        attempt = 0

        while attempt < self.max_retries:
            try:
                response = self.client.models.generate_content(
                    model=self.current_model(),
                    contents=prompt,
                    config=self.extract_config,
                )
            except Exception as e:
                attempt = self.handle_error(str(e), attempt)
                continue

            try:
                if response.text is None:
                    raise ValueError("extraction response.text is None (empty or blocked response).")
                raw = response.text.strip()
                match = re.search(r"\[.*\]", raw, re.DOTALL)
                if not match:
                    raise ValueError("no json array found in extraction response.")
                parsed = json.loads(match.group())
                if len(parsed) != len(profiles):
                    raise ValueError(f"expected {len(profiles)} items, got {len(parsed)}.")
            except Exception as e:
                self.log.error(f"Failed to parse extraction response (attempt {attempt + 1}/{self.max_retries}): {e}", exc_info=True)
                attempt += 1
                continue

            try:
                results = []
                for item in parsed:
                    result = empty()
                    for key in item:
                        if key in result:
                            result[key] = item[key]
                    result["error_log"] = None

                    # resolve skills through taxonomy: exact match → fuzzy → new entry
                    # skill_category is authoritative from taxonomy once a skill is known,
                    # so the same skill never gets classified differently across calls.
                    skills_raw = result.get("skills") or []
                    categories_raw = result.get("skill_category") or []
                    proficiencies_raw = result.get("proficiency_level") or []

                    # pad/truncate to match skills length before resolving
                    if len(categories_raw) != len(skills_raw):
                        categories_raw = (
                            categories_raw + ["Uncategorized / Others"] * len(skills_raw)
                        )[:len(skills_raw)]
                    if len(proficiencies_raw) != len(skills_raw):
                        proficiencies_raw = (
                            proficiencies_raw + ["Not mentioned"] * len(skills_raw)
                        )[:len(skills_raw)]

                    resolved_skills, resolved_cats, resolved_profs = [], [], []
                    for skill, cat, prof in zip(skills_raw, categories_raw, proficiencies_raw):
                        try:
                            canonical, resolved_cat = self.unpack_taxonomy_resolve(
                                self.skills.resolve(skill, cat),
                                fallback_category=cat,
                            )
                        except Exception as e:
                            self.log.warning(f"Skill taxonomy resolve failed for '{skill}': {e} — keeping raw value.")
                            canonical, resolved_cat = skill, cat
                        if canonical:
                            resolved_skills.append(canonical)
                            resolved_cats.append(resolved_cat)
                            resolved_profs.append(prof)

                    if "skills" in result:
                        result["skills"] = resolved_skills
                    if "skill_category" in result:
                        result["skill_category"] = resolved_cats
                    if "proficiency_level" in result:
                        result["proficiency_level"] = resolved_profs

                    # resolve industries similarly
                    industries_raw = result.get("industries") or []
                    industry_cats_raw = result.get("industry_category") or []
                    if len(industry_cats_raw) != len(industries_raw):
                        industry_cats_raw = (
                            industry_cats_raw + ["Uncategorized"] * len(industries_raw)
                        )[:len(industries_raw)]

                    resolved_inds, resolved_ind_cats = [], []
                    for ind, ind_cat in zip(industries_raw, industry_cats_raw):
                        try:
                            canonical, resolved_cat = self.unpack_taxonomy_resolve(
                                self.industries.resolve(ind, ind_cat),
                                fallback_category=ind_cat,
                            )
                        except Exception as e:
                            self.log.warning(f"Industry taxonomy resolve failed for '{ind}': {e} — keeping raw value.")
                            canonical, resolved_cat = ind, ind_cat
                        if canonical:
                            resolved_inds.append(canonical)
                            resolved_ind_cats.append(resolved_cat)

                    if "industries" in result:
                        result["industries"] = resolved_inds
                    if "industry_category" in result:
                        result["industry_category"] = resolved_ind_cats

                    results.append(result)

                # persist taxonomy if anything changed this batch
                if self.skills.dirty:
                    try:
                        self.skills.save()
                    except Exception as e:
                        self.log.error(f"Failed to save skills taxonomy: {e}")
                if self.industries.dirty:
                    try:
                        self.industries.save()
                    except Exception as e:
                        self.log.error(f"Failed to save industries taxonomy: {e}")

                return results

            except Exception as e:
                self.log.error(f"Failed to build results from parsed response: {e}", exc_info=True)
                attempt = self.handle_error(str(e), attempt)

        return fallback

    # main run logic
    
    def run(self) -> tuple[pd.DataFrame, int]:
        """main pipeline. returns (df, status) where status=1 means fully done.

        two modes:
        - fresh run:  no checkpoint exists, run relevance + extraction on all rows
        - catch-up:   checkpoint exists, filter is_processed=False, run extraction only,
                      union results back into main df

        catch-up mode is triggered automatically when a checkpoint exists and
        there are rows with is_processed=False — these are rows that previously
        failed or were skipped.

        example catch-up flow:
            df (200 rows): 180 is_processed=True, 20 is_processed=False
            → df_todo = 20 rows
            → run extraction on df_todo only
            → df.update(df_todo) merges results back
            → save full df (200 rows)
        """
        df = self.normalize_output_schema(self.df)

        # check if there is any checkpoint
        is_catchup = self.has_checkpoint()

        if is_catchup:
            try:
                df = self.normalize_output_schema(pd.read_parquet(self.output_parquet))
            except Exception as e:
                self.log.error(f"Failed to read checkpoint '{self.output_parquet}': {e} — falling back to fresh run.")
                is_catchup = False

            df_done = df[df["is_processed"] == True].copy()
            df_todo = df[df["is_processed"] != True].copy()

            if df_todo.empty:
                self.log.info("All rows already processed. nothing to do.")
                return self.normalize_output_schema(df), 1

            self.log.info(
                f"catch-up mode: {len(df_todo)} unprocessed rows, "
                f"{len(df_done)} already done."
            )
            # skip relevance in catch-up — rows were already deemed relevant
            # in the previous run; only failed/incomplete ones remain
            relevant_indices = df_todo.index.tolist()

        else:
            # step 1: relevance check
            todo_indices = df.index.tolist()
            self.log.info(
                f"Fresh run: {len(todo_indices)} rows | "
                f"Relevance batch size={self.relevance_batch_size}"
            )

            relevance_map: dict[int, bool] = {}
            job_relevance_map: dict[int, bool] = {}
            rel_batches = list(range(0, len(todo_indices), self.relevance_batch_size))

            for rb_num, chunk_start in enumerate(rel_batches, 1):
                chunk_idx = todo_indices[chunk_start: chunk_start + self.relevance_batch_size]
                profiles = self.build_profiles(chunk_idx, df)
                self.log.info(
                    f"relevance batch {rb_num}/{len(rel_batches)} | "
                    f"key #{self.key_idx + 1} | {self.model_label()}"
                )
                flags = self.check_relevance_batch(profiles)
                for profile, flag in zip(profiles, flags):
                    idx = profile["idx"]
                    job_relevance_map[idx] = flag["is_job_relevant"]
                    relevance_map[idx] = flag["is_job_relevant"] and flag["is_data_relevant"]

            for idx in todo_indices:
                if self.check_job_relevance:
                    df.at[idx, "is_job_relevant"] = job_relevance_map.get(idx, True)
                if not relevance_map.get(idx, True):
                    df.at[idx, "is_data_relevant"] = False
                    df.at[idx, "is_processed"] = True  # mark done (skipped, not retried)

            relevant_indices = [i for i in todo_indices if relevance_map.get(i, True)]
            skipped = len(todo_indices) - len(relevant_indices)
            self.log.info(
                f"Relevance done: {len(relevant_indices)} relevant, {skipped} skipped."
            )

            if not relevant_indices:
                self.log.info("No relevant rows to extract. saving and exiting.")
                self.save(df)
                return self.normalize_output_schema(df), 1

            df_todo = df.loc[relevant_indices].copy()

        # step 2: full extraction
        total_batches = (len(relevant_indices) + self.batch_size - 1) // self.batch_size
        self.log.info(
            f"Extraction: {len(relevant_indices)} rows | "
            f"Batch size={self.batch_size} | {total_batches} batches"
        )

        for batch_num, chunk_start in enumerate(range(0, len(relevant_indices), self.batch_size), 1):
            chunk_idx = relevant_indices[chunk_start: chunk_start + self.batch_size]
            profiles = self.build_profiles(chunk_idx, df_todo)

            self.log.info(
                f"Batch {batch_num}/{total_batches} | "
                f"Key #{self.key_idx + 1} | {self.model_label()}"
            )
            results = self.process_batch(profiles)

            for profile, result in zip(profiles, results):
                idx = profile["idx"]
                has_error = bool(result.get("error_log"))

                try:
                    for field, value in result.items():
                        if field == "error_log":
                            df_todo.at[idx, "error_log"] = value if has_error else None
                        else:
                            if field not in df_todo.columns:
                                df_todo[field] = None
                            if df_todo[field].dtype != object:
                                df_todo[field] = df_todo[field].astype(object)
                            df_todo.at[idx, field] = value

                    df_todo.at[idx, "is_data_relevant"] = True
                    df_todo.at[idx, "extracted_at"] = datetime.now(timezone.utc).isoformat()

                    # flag is_processed=True immediately on success, False on error
                    # so catch-up knows exactly which rows to retry next run
                    df_todo.at[idx, "is_processed"] = not has_error
                except Exception as e:
                    self.log.error(f"Failed to write result back to df for row {idx}: {e}")
                    df_todo.at[idx, "error_log"] = f"result write-back failed: {e}"
                    df_todo.at[idx, "is_processed"] = False

            # save checkpoint after every batch
            if is_catchup:
                df.update(df_todo)
                self.save(df)
            else:
                self.save(df_todo)

            self.log.debug(f"Checkpoint saved after batch {batch_num}.")
            time.sleep(self.request_delay)

        if is_catchup:
            df.update(df_todo)
        else:
            df = df_todo

        not_processed = len(df[df["is_processed"] != True])
        if not_processed > 0:
            self.log.warning(f"{not_processed} rows not processed — run again to auto-retry via catch-up.")
            status = 0
        else:
            self.log.info("All done! no errors.")
            status = 1

        self.save(df)
        df = self.normalize_output_schema(df)
        self.log.info(f"Saved to {self.output_parquet}")
        return df, status