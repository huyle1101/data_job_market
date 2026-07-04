"""
transform_utils.py
===================
Pure data-processing library. This is `api_utils.py` with every live model-calling
concern removed (no google.genai, no ProviderPool, no API keys, no retry/backoff,
no request_delay sleeps).

This module is copied verbatim into kaggle/local_utils/shared/ and is used by all
three phases of the pipeline, each phase touching a different subset of it:

  Phase A (local, prep)      -> schema/config resolution + row_to_text/build_profiles
                                 to produce the export payload for Kaggle
  Phase B (Kaggle, extract)  -> build_relevance_prompt / build_extract_prompt to
                                 assemble prompts, parse_relevance_response /
                                 parse_extract_response to parse the local model's
                                 output. Taxonomy is read here with status == confirmed only, but
                                 never resolved/written here.
  Phase C (local, finalize)  -> resolve_result_taxonomy to canonicalize skills/
                                 industries against the local TaxonomyStore, plus
                                 checkpoint merge + save.

No function here ever calls a model or makes a network request.
"""

import json
import re
import logging
from pathlib import Path
from typing import Optional
import pandas as pd

from shared.config import INDUSTRY_CATEGORY_MAP

_logger = logging.getLogger(__name__)
shared_dir = Path(__file__).resolve().parent

# helper cols are always present in df but never sent to the model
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

# derived from config.py's INDUSTRY_CATEGORY_MAP so there is one source of truth
# for the 12 parent industry categories, instead of a second hardcoded copy.
industry_category_enum = list(INDUSTRY_CATEGORY_MAP.keys())

city_name_enum = [
    "Hanoi", "Hue", "Lai Chau", "Dien Bien", "Son La", "Lang Son", "Quang Ninh",
    "Thanh Hoa", "Nghe An", "Ha Tinh", "Cao Bang", "Tuyen Quang", "Lao Cai",
    "Thai Nguyen", "Phu Tho", "Bac Ninh", "Hung Yen", "Hai Phong", "Ninh Binh",
    "Quang Tri", "Da Nang", "Quang Ngai", "Gia Lai", "Khanh Hoa", "Lam Dong",
    "Dak Lak", "Ho Chi Minh City", "Dong Nai", "Tay Ninh", "Can Tho", "Vinh Long",
    "Dong Thap", "Ca Mau", "An Giang",
]

# full set of staging-table columns. Any staging column not listed in
# untouch/context/fill_null is treated as to_extract and requested from the model.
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


# ---------------------------------------------------------------------------
# Prompt template loading (pure text — used on the Kaggle side to assemble
# prompts, kept here since this whole module is copied into kaggle/local_utils/)
# ---------------------------------------------------------------------------

def load_prompt(name: str) -> str:
    if name not in prompt_cache:
        path = shared_dir / f"{name}.md"
        try:
            prompt_cache[name] = path.read_text(encoding="utf-8")
        except OSError:
            _logger.error(f"Failed to read prompt file '{path}'.", exc_info=True)
            return ""
    return prompt_cache[name]


def load_prompt_parts(name: str) -> tuple[str, dict[str, str], str]:
    """Parse a field-templated .md into (header, {field: block_text}, footer)."""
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
            _logger.error(f"Failed to parse prompt template '{name}'.", exc_info=True)
            prompt_parts_cache[name] = (raw, {}, "")
    return prompt_parts_cache[name]


def select_field_blocks(blocks: dict[str, str], requested_fields: list[str]) -> list[str]:
    """Only include field instruction blocks this run actually needs."""
    wanted = set(requested_fields)
    return [
        block for key, block in blocks.items()
        if wanted & field_groups.get(key, {key})
    ]


def load_confirmed_canonical_names(
    taxonomy_path: str | Path,
    taxonomy_label: str = "taxonomy",
    log: Optional[logging.Logger] = None,
) -> list[str]:
    """Return unique canonical names whose taxonomy status is confirmed.

    This is the only approved helper for building Kaggle prompt taxonomy lists.
    It reads the JSON snapshot directly and excludes pending_review / rejected
    entries so the model only sees reviewed canonical names.
    """
    path = Path(taxonomy_path)
    data = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(data, dict):
        items = data.values()
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError(f"Unsupported taxonomy JSON shape in {path}: {type(data).__name__}")

    names: list[str] = []
    seen: set[str] = set()
    skipped_non_confirmed = 0

    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("status", "")).strip().lower() != "confirmed":
            skipped_non_confirmed += 1
            continue
        canonical = str(item.get("canonical") or "").strip()
        if canonical and canonical not in seen:
            names.append(canonical)
            seen.add(canonical)

    message = (
        f"Loaded {len(names)} confirmed {taxonomy_label} taxonomy names "
        f"from {path.name}; skipped {skipped_non_confirmed} non-confirmed entries."
    )
    if log:
        log.info(message)
    else:
        _logger.info(message)

    return names


# ---------------------------------------------------------------------------
# Schema helpers (Phase A + Phase C)
# ---------------------------------------------------------------------------

def add_missing_columns(df: pd.DataFrame, cols: list[str]) -> list[str]:
    """Ensure df has every column in cols. Returns the columns that were added."""
    missing = [col for col in cols if col not in df.columns]
    for col in missing:
        df[col] = None
    return missing


def ordered_stg_fields(fields) -> list[str]:
    """Return fields in stg_cols order, with any non-stg fields appended."""
    field_set = set(fields)
    ordered = [col for col in stg_cols if col in field_set]
    ordered += [col for col in fields if col not in set(stg_cols) and col not in ordered]
    return ordered


def expand_linked_fields(fields: list[str]) -> list[str]:
    """Request linked/parallel columns together (e.g. skills + skill_category +
    proficiency_level always travel as a set so the arrays stay aligned)."""
    expanded = set(fields)
    for group in field_groups.values():
        if expanded & group:
            expanded |= group
    return ordered_stg_fields(expanded)


def normalize_output_schema(df: pd.DataFrame) -> pd.DataFrame:
    """Guarantee output contains the full staging schema and helper cols."""
    add_missing_columns(df, stg_cols + helper_cols)
    preferred = stg_cols + helper_cols
    preferred_set = set(preferred)
    extras = [col for col in df.columns if col not in preferred_set]
    return df[preferred + extras]


# ---------------------------------------------------------------------------
# Config resolution (Phase A) — untouch / context / fill_null -> field lists
# ---------------------------------------------------------------------------

def resolve_to_extract(config: dict) -> list[str]:
    """stg cols not explicitly classified in config = real extraction targets."""
    untouch = set(config.get("untouch", []))
    context = set(config.get("context", []))
    fill_null = set(config.get("fill_null", []))
    return ordered_stg_fields(set(stg_cols) - (untouch | context | fill_null))


def resolve_llm_fields(df: pd.DataFrame, config: dict, log: logging.Logger) -> list[str]:
    """Check fill_null cols against the full df once.
    Cols with no nulls are silently promoted to untouch (skipped)."""
    fields = []
    for col in config.get("fill_null", []):
        if col not in df.columns:
            log.warning(f"Column '{col}' listed in fill_null but not found in df, skipping.")
            continue
        if df[col].isna().any():
            fields.append(col)
        else:
            log.info(f"Column '{col}' has no nulls, treated as untouch, skipping model request.")
    return fields


def resolve_requested_fields(df: pd.DataFrame, config: dict, log: logging.Logger) -> tuple[list[str], list[str], list[str]]:
    """Returns (to_extract, fill_null_fields, llm_fields) — the final field
    list the model must return for this run, with linked fields expanded."""
    to_extract = resolve_to_extract(config)
    fill_null_fields = resolve_llm_fields(df, config, log)
    requested = ordered_stg_fields(set(to_extract) | set(fill_null_fields))
    llm_fields = expand_linked_fields(requested)
    return to_extract, fill_null_fields, llm_fields


def is_facebook_style_platform(platform: str) -> bool:
    """check_job_relevance only applies to facebook — other platforms are
    structured job boards where every post is assumed to be a real job ad."""
    return platform.strip().lower() == "facebook"


# ---------------------------------------------------------------------------
# Row -> prompt text (Phase A builds these; Phase B/Kaggle assembles them
# into full prompts)
# ---------------------------------------------------------------------------

def has_value(val) -> bool:
    """Return false for None, NaN, empty string, or empty list."""
    if val is None:
        return False
    try:
        if pd.isna(val):
            return False
    except (TypeError, ValueError):
        pass
    return str(val).strip() not in ("", "[]")


def row_to_text(row: pd.Series, context_cols: list[str], llm_fields: list[str], log: logging.Logger) -> str:
    """Serialize a row to plain text for the prompt. Only context cols + fields
    the model must return are included — untouch cols never get shown."""
    try:
        visible_cols = list(context_cols) + list(llm_fields)
        lines = [
            f"{col}: {row[col]}"
            for col in visible_cols
            if col in row.index and has_value(row[col])
        ]
        return "\n".join(lines) if lines else "(no data)"
    except Exception as e:
        log.warning(f"Row_to_text failed for row (index={getattr(row, 'name', '?')}): {e}, using fallback.")
        return "(no data)"


def build_profiles(chunk_idx: list, df: pd.DataFrame, context_cols: list[str],
                    llm_fields: list[str], log: logging.Logger) -> list[dict]:
    """Build a list of {"idx": <df index>, "raw_text": <serialized row>} for a
    chunk of row indices. idx is preserved so results map back to the right row."""
    profiles = []
    for idx in chunk_idx:
        try:
            raw_text = row_to_text(df.loc[idx], context_cols, llm_fields, log)
        except KeyError:
            log.warning(f"Build_profiles: index {idx} not found in df, skipping.")
            continue
        except Exception as e:
            log.warning(f"Build_profiles: failed to serialize row {idx}: {e}, using fallback.")
            raw_text = "(no data)"
        profiles.append({"idx": idx, "raw_text": raw_text})
    return profiles


# ---------------------------------------------------------------------------
# Prompt assembly (Phase B / Kaggle side — pure text building, no model call)
# ---------------------------------------------------------------------------

def build_relevance_prompt(profiles: list[dict], check_job_relevance: bool) -> str:
    """is_job_relevant key/rules are only injected when platform=facebook."""
    profile_blocks = "\n".join(
        f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles)
    )

    job_relevance_key = ""
    job_relevance_rules = ""
    if check_job_relevance:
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


def build_extract_prompt(profiles: list[dict], llm_fields: list[str],
                          skills_canonical_names: list[str],
                          industries_canonical_names: list[str],
                          log: logging.Logger) -> str:
    """Build the full extraction prompt using field blocks from batch_extract.md.

    skills_canonical_names / industries_canonical_names should be produced by
    load_confirmed_canonical_names(...) so the model only sees taxonomy entries
    whose status is confirmed. This is the only taxonomy touchpoint on the
    Kaggle side — nothing here writes to the taxonomy, it only reads a list of
    names passed in.
    """
    try:
        category_lines = "\n".join(f'  - "{c}"' for c in skill_category_enum)
        industry_category_lines = "\n".join(f'  - "{c}"' for c in industry_category_enum)
        city_enum_lines = ", ".join(f'"{c}"' for c in city_name_enum)
        canonical_skills_lines = ", ".join(f'"{s}"' for s in skills_canonical_names)
        canonical_industries_lines = ", ".join(f'"{i}"' for i in industries_canonical_names)
        # skill_category / proficiency_level / industry_category are never
        # separate top-level JSON keys the model emits — they live embedded
        # inside each object in the skills / industries arrays instead (see
        # the "skills" and "industries" FIELD blocks). Requesting them as
        # their own parallel-array keys is what caused the model to lose
        # sync between arrays (repetition loops, malformed JSON from
        # mid-generation self-correction). llm_fields still carries them
        # for output-column bookkeeping in the notebook/DB, just not here.
        embedded_subfields = {"skill_category", "proficiency_level", "industry_category"}
        model_facing_fields = [f for f in llm_fields if f not in embedded_subfields]
        keys_list = ", ".join(f'"{f}"' for f in model_facing_fields)
        profile_blocks = "\n".join(
            f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles)
        )

        header, field_blocks, footer = load_prompt_parts("batch_extract")
        body = "\n\n".join(select_field_blocks(field_blocks, llm_fields))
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
        log.error("Failed to build extraction prompt.", exc_info=True)
        return ""


# ---------------------------------------------------------------------------
# Response parsing (Phase B / Kaggle side — pure JSON parsing, no model call,
# no taxonomy. The retry loop around a model call lives in the Kaggle notebook,
# which calls these once per attempt.)
# ---------------------------------------------------------------------------

def extract_json_array(raw: str) -> Optional[str]:
    """Return the first *complete, bracket-balanced* JSON array found in raw.

    Replaces the old greedy regex approach (re.search on '[' ... ']'), which is
    greedy and has no notion of JSON structure: it simply grabs everything
    between the FIRST '[' and the LAST ']' in the whole string. If the model
    echoes part of the instructions/format example before its real answer (a
    common failure mode for small local models under batched load), that
    produces two separate '[...]' blocks, and the greedy regex stitches them
    together into one invalid JSON blob — the exact "Expecting ',' delimiter"
    errors seen in the extraction logs, always at the same structural offset
    because the surrounding prompt template is identical every call.

    This scans forward from the first '[', tracking bracket depth while
    respecting quoted strings/escapes, and returns as soon as the array that
    started at that '[' closes. Any trailing text after it (or a stray '['
    later in raw) is ignored. If the array never closes (e.g. output was
    truncated by max_tokens), returns None so the caller retries instead of
    trying to json.loads a corrupted string.
    """
    start = raw.find("[")
    if start == -1:
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return raw[start:i + 1]
    return None


def parse_relevance_response(raw: str, expected_len: int, check_job_relevance: bool) -> Optional[list[dict]]:
    """Parse one relevance-check model response. Returns None on failure so the
    caller's retry loop knows to try again; raises nothing itself."""
    if not raw or not raw.strip():
        return None
    json_str = extract_json_array(raw)
    if not json_str:
        return None
    try:
        parsed = json.loads(json_str)
    except json.JSONDecodeError:
        return None
    if len(parsed) != expected_len:
        return None
    return [
        {
            "is_data_relevant": bool(item.get("is_data_relevant", False)),
            "is_job_relevant": (
                bool(item.get("is_job_relevant", False)) if check_job_relevance else True
            ),
        }
        for item in parsed
    ]


def _unpack_skill_objects(raw_skills) -> tuple[list, list, list]:
    """Split an array of {"name","category","proficiency"} objects into three
    aligned flat lists for the (skills, skill_category, proficiency_level)
    output columns. Each object is self-contained, so there is no length-sync
    step needed here — unlike the old parallel-array format, one malformed
    or missing sub-field can only affect its own skill, never shift every
    skill after it out of alignment.

    Tolerates a plain string instead of an object (model reverting to the
    old flat-string habit) by filling in safe defaults, so a partial slip
    back to the old format degrades gracefully instead of failing the whole
    row.
    """
    names, categories, proficiencies = [], [], []
    for item in raw_skills or []:
        if isinstance(item, dict):
            name = item.get("name") or item.get("skill")
            if not name:
                continue
            names.append(str(name))
            categories.append(item.get("category") or "Uncategorized / Others")
            proficiencies.append(item.get("proficiency") or item.get("proficiency_level") or "Not Mentioned")
        elif isinstance(item, str) and item.strip():
            names.append(item)
            categories.append("Uncategorized / Others")
            proficiencies.append("Not Mentioned")
    return names, categories, proficiencies


def _unpack_industry_objects(raw_industries) -> tuple[list, list]:
    """Split an array of {"name","category"} objects into two aligned flat
    lists for the (industries, industry_category) output columns. Same
    self-contained-object rationale as _unpack_skill_objects."""
    names, categories = [], []
    for item in raw_industries or []:
        if isinstance(item, dict):
            name = item.get("name") or item.get("industry")
            if not name:
                continue
            names.append(str(name))
            categories.append(item.get("category") or "Uncategorized")
        elif isinstance(item, str) and item.strip():
            names.append(item)
            categories.append("Uncategorized")
    return names, categories


def parse_extract_response(raw: str, expected_len: int, llm_fields: list[str]) -> Optional[list[dict]]:
    """Parse one extraction model response into a list of raw (not yet taxonomy-
    resolved) result dicts. skills/industries arrive from the model as arrays
    of self-contained objects (see batch_extract.md) and are unpacked here
    into the flat (skills, skill_category, proficiency_level) / (industries,
    industry_category) columns the rest of the pipeline expects.
    Returns None on failure so the caller's retry loop knows to try again."""
    if not raw or not raw.strip():
        return None
    json_str = extract_json_array(raw)
    if not json_str:
        return None
    try:
        parsed = json.loads(json_str)
    except json.JSONDecodeError:
        return None
    if len(parsed) != expected_len:
        return None

    empty = lambda: {f: None for f in llm_fields}
    results = []
    for item in parsed:
        result = empty()
        for key in item:
            if key in result:
                result[key] = item[key]
        result["error_log"] = None

        if "skills" in result:
            names, categories, proficiencies = _unpack_skill_objects(result.get("skills"))
            result["skills"] = names
            result["skill_category"] = categories
            result["proficiency_level"] = proficiencies

        if "industries" in result:
            names, categories = _unpack_industry_objects(result.get("industries"))
            result["industries"] = names
            result["industry_category"] = categories

        results.append(result)
    return results


# ---------------------------------------------------------------------------
# Taxonomy resolution (Phase C ONLY — local. Kaggle never calls these; it only
# reads confirmed_canonical_names to build prompts.)
# ---------------------------------------------------------------------------

def unpack_taxonomy_resolve(resolve_result, fallback_category=None):
    """Normalize TaxonomyStore.resolve output — (canonical_name, is_new, match_tier)
    — to (canonical, category). Category always comes from fallback_category since
    resolve()'s tuple form doesn't carry one."""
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
        canonical = resolve_result[0] if len(resolve_result) >= 1 else None
        return canonical, fallback_category
    return resolve_result, fallback_category


def resolve_result_taxonomy(result: dict, skills_store, industries_store, log: logging.Logger) -> dict:
    """Resolve a single raw extraction result's skills/industries arrays against
    the local TaxonomyStore instances, in place logic returning a new dict.
    Mutates skills_store/industries_store (may set .dirty = True) — caller is
    responsible for calling .save() on them afterward."""
    skills_raw = result.get("skills") or []
    cats_raw = result.get("skill_category") or []
    profs_raw = result.get("proficiency_level") or []

    resolved_skills, resolved_cats, resolved_profs = [], [], []
    for skill, cat, prof in zip(skills_raw, cats_raw, profs_raw):
        try:
            canonical, resolved_cat = unpack_taxonomy_resolve(
                skills_store.resolve(skill, cat), fallback_category=cat,
            )
        except Exception as e:
            log.warning(f"Skill taxonomy resolve failed for '{skill}': {e}, keeping raw value.")
            canonical, resolved_cat = skill, cat
        if canonical:
            resolved_skills.append(canonical)
            resolved_cats.append(resolved_cat)
            resolved_profs.append(prof)

    if "skills" in result:
        result["skills"] = resolved_skills
        result["skill_category"] = resolved_cats
        result["proficiency_level"] = resolved_profs

    industries_raw = result.get("industries") or []
    industry_cats_raw = result.get("industry_category") or []

    resolved_inds, resolved_ind_cats = [], []
    for ind, ind_cat in zip(industries_raw, industry_cats_raw):
        try:
            canonical, resolved_cat = unpack_taxonomy_resolve(
                industries_store.resolve(ind, ind_cat), fallback_category=ind_cat,
            )
        except Exception as e:
            log.warning(f"Industry taxonomy resolve failed for '{ind}': {e}, keeping raw value.")
            canonical, resolved_cat = ind, ind_cat
        if canonical:
            resolved_inds.append(canonical)
            resolved_ind_cats.append(resolved_cat)

    if "industries" in result:
        result["industries"] = resolved_inds
        result["industry_category"] = resolved_ind_cats

    return result


# ---------------------------------------------------------------------------
# Checkpoint I/O (Phase A export + Phase C save)
# ---------------------------------------------------------------------------

def has_checkpoint(output_path: str, log: logging.Logger) -> bool:
    try:
        if Path(output_path).exists():
            log.info(f"Found checkpoint at {output_path}.")
            return True
    except OSError as e:
        log.warning(f"Could not check checkpoint path '{output_path}': {e}, starting fresh.")
    log.info("No checkpoint found, starting fresh.")
    return False


def save(df: pd.DataFrame, output_path: str, log: logging.Logger):
    try:
        normalize_output_schema(df).to_parquet(output_path, index=False)
    except Exception:
        log.error(f"Failed to save checkpoint to '{output_path}'.", exc_info=True)
        raise