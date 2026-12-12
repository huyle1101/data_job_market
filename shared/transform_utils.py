import json
import re
import logging
from pathlib import Path
from typing import Optional, Literal, Tuple
import pandas as pd
import numpy as np

_logger = logging.getLogger(__name__)
shared_dir = Path(__file__).resolve().parent
from shared.config import (
    STG_COLS as stg_cols,
    CITY_NAMES as city_name_enum,
    INDUSTRY_CATEGORIES as industry_category_enum,
    SKILL_CATEGORIES as skill_category_enum,
    PROFICIENCY_LEVELS as skill_proficiency_enum,
    EMPLOYMENT_TYPES as employment_type_enum,
    SENIORITY_LEVELS as seniority_level_enum,
    EDUCATION_LEVELS as education_level_enum,
    WORK_TYPES as work_type_enum,
    SALARY_CURRENCIES as salary_currency_enum,
    SALARY_UNITS as salary_unit_enum,
    KEYWORDS as keyword_enum,
    WARD_DISTRICT_TO_CITY,
)
import difflib
import unicodedata

# helper cols are always present in df but never sent to the model
helper_cols = ["is_job_relevant", "is_data_relevant", "is_processed", "error_log"]


def load_prompt(name: str) -> str:
    """Read prompt text from prompt file."""
    path = shared_dir / f"{name}.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        _logger.error(f"Failed to read prompt file '{path}'", exc_info=True)
        return ""

def load_prompt_parts() -> tuple[str, dict[str, str], str]:
    """Extract header, field blocks + instructions and footer from a prompt file."""
    raw = load_prompt("batch_extract")

    field_block_re = re.compile(
        r"<!-- FIELD: (.*?) -->\n(.*?)\n<!-- /FIELD -->",
        re.DOTALL,
    )
    matches = list(field_block_re.finditer(raw)) 

    blocks = {m.group(1).strip(): m.group(2).strip("\n") for m in matches}
    header = raw[:matches[0].start()].rstrip()
    footer = raw[matches[-1].end():].lstrip()

    return header, blocks, footer
'''
header = You are a Data Engineer.......Field-by-field rules for every key listed above:

blocks = {
    "title": title_instruction
    "benefits": benefits_instruction
    etc.
    }
    
footer = Rules:
- If data is missing for a field, use null (or [] for arrays).
etc.
'''

# header, blocks, footer, matches = load_prompt_parts()
# print(matches)


# fields that must always be requested together (linked columns)
field_groups: dict[str, set[str]] = {
    "skills": {"skills", "skill_category", "proficiency_level"},
    "industry": {"industry", "industry_category"},
}

def select_field_blocks(blocks: dict[str, str], llm_fields: list[str]) -> list[str]:
    """Only include instructions of fields that are requested (llm_fields) in the prompt body; don't include column names since they're already in the prompt."""
    requested = set(llm_fields)
    
    return [
        instruction 
        for name, instruction in blocks.items() 
        if requested & field_groups.get(name, {name})
        # if field name is in field_groups, get the linked fields, otherwise just use the field name itself in a set
    ]


def load_confirmed_canonical_names(
    taxonomy_path: str | Path,
    taxonomy_label: Literal["skill", "industries"],
    log,
) -> list[str]:
    """Used in run_extraction notebook, remember the logging variable is named "log"."""
    path = Path(taxonomy_path)
    data = json.loads(path.read_text(encoding="utf-8"))

    items = data.values()
    
    names = []
    seen = set()
    skipped_non_confirmed = 0

    for item in items:
        if str(item.get("status", "")).strip().lower() != "confirmed":
            skipped_non_confirmed += 1
            continue
        canonical = str(item.get("canonical") or "").strip()
        if canonical and canonical not in seen:
            names.append(canonical)
            seen.add(canonical)

    message = (
        f"Loaded {len(names)} confirmed {taxonomy_label} taxonomy names "
        f"from {path.name}; skipped {skipped_non_confirmed} non-confirmed entries"
    )
    
    log.info(message)

    return names

def add_missing_columns(df: pd.DataFrame, cols: list[str]) -> list[str]:
    """Add missing columns (not in stg_cols + helper_cols) with None as value placeholder."""
    missing = [col for col in cols if col not in df.columns]
    for col in missing:
        df[col] = None

def ordered_stg_fields(fields) -> list[str]:
    """Return column list in stg_col order, with helper cols appended."""
    fields_to_place = set(fields)
    stg_cols_set = set(stg_cols)

    # known staging columns first, in stg_cols' canonical order
    result = [col for col in stg_cols if col in fields_to_place]

    # append cols not in stg_col
    for col in fields:
        if col not in stg_cols_set and col not in result:
            result.append(col)

    return result

def expand_linked_fields(fields: list[str]) -> list[str]:
    """Detect if a column is in linked fields, if yes -> expand a single column to a complete group."""
    expanded = set(fields)
    for linked_group in field_groups.values():
        any_field_in_group_was_requested = bool(expanded & linked_group)
        if any_field_in_group_was_requested:
            expanded.update(linked_group)
    return ordered_stg_fields(expanded)


def normalize_output_schema(df: pd.DataFrame) -> pd.DataFrame:
    """Guarantee that the output df has all staging + helper columns, in canonical order."""
    add_missing_columns(df, stg_cols + helper_cols)
    preferred = stg_cols + helper_cols
    preferred_set = set(preferred)
    extras = [col for col in df.columns if col not in preferred_set]
    return df[preferred + extras]

def resolve_requested_fields(
    df: pd.DataFrame,
    config: json,
    log: logging.Logger,
) -> tuple[list[str], list[str], list[str]]:
    """Construct to_extract, fill_null_fields, llm_fields from the requested columns and df's columns."""
    untouch_cols = config['untouch']
    context_cols = config['context']
    fill_null_cols = config['fill_null']

    handled = set(untouch_cols) | set(context_cols) | set(fill_null_cols)
    to_extract = ordered_stg_fields(set(stg_cols) - handled)

    fill_null_fields = []
    for col in fill_null_cols:

        # an empty list counts as empty too, isna() would miss it
        if not df[col].apply(has_value).all():
            fill_null_fields.append(col)
        else:
            log.info(f"Column '{col}' has no nulls, treated as untouch, skipping model request")

    requested = ordered_stg_fields(set(to_extract) | set(fill_null_fields))
    llm_fields = expand_linked_fields(requested)
    return to_extract, fill_null_fields, llm_fields

def platform_is_facebook(platform: str) -> bool:
    """Check if platform is Facebook -> decides whether to check job_relevant or not."""
    return platform.strip().lower() == "facebook"

def has_value(val) -> bool:
    """Check if a col has a value or not."""
    if val is None:
        return False
    try:
        if pd.isna(val):
            return False
    except (TypeError, ValueError):
        # pd.isna() raises instead of returning a plain bool when val is a
        # list/array (e.g. skills column) — ambiguous truth value. Fall
        # through to the string check below in that case.
        pass
    return str(val).strip() not in ("", "[]")

def row_to_text(row: pd.Series, context_cols: list[str], llm_fields: list[str], log: logging.Logger) -> str:
    """Turn a row into plain text for the model, only including context_cols + llm_fields; llm_fields is included here since model will be asked to return them, so they should be visible to the model."""
    try:
        visible_cols = list(context_cols) + list(llm_fields)
        lines = [
            f"{col}: {row[col]}"
            for col in visible_cols
            if col in row.index and has_value(row[col]) # row.index -> all column names
        ]
        return "\n".join(lines) if lines else "(no data)"
    except Exception as e:
        log.warning(f"Row_to_text failed for row (index={getattr(row, 'name', '?')}): {e}, using fallback")
        return "(no data)"
'''
output example:
title: Data Analyst
job_description: ......
skills: (no data) <llm_fields>
'''

def build_profiles(chunk_idx: list, df: pd.DataFrame, context_cols: list[str],
                    llm_fields: list[str], log: logging.Logger) -> list[dict]:
    """Build a list of {"idx": <df index>, "raw_text": <serialized row>} for a chunk of row indices; idx is preserved so results map back to the right row."""
    profiles = []
    for idx in chunk_idx:
        try:
            raw_text = row_to_text(df.loc[idx], context_cols, llm_fields, log)
        except KeyError:
            log.warning(f"Build_profiles: index {idx} not found in df, skipping")
            continue
        except Exception as e:
            log.warning(f"Build_profiles: failed to serialize row {idx}: {e}, using (no data) fallback")
            raw_text = "(no data)"
        profiles.append({"idx": idx, "raw_text": raw_text})
    return profiles


def build_relevance_prompt(profiles: list[dict], check_job_relevance: bool) -> str:
    profile_blocks = "\n".join(
        f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles)
    )

    # check job relevance prompt is only injected to prompt file if platform is Facebook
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
    try:
        category_lines = "\n".join(f'  - "{c}"' for c in skill_category_enum)
        industry_category_lines = "\n".join(f'  - "{c}"' for c in industry_category_enum)
        city_enum_lines = ", ".join(f'"{c}"' for c in city_name_enum)
        canonical_skills_lines = ", ".join(f'"{s}"' for s in skills_canonical_names)
        canonical_industries_lines = ", ".join(f'"{i}"' for i in industries_canonical_names)
        embedded_subfields = {"skill_category", "proficiency_level", "industry_category"}
        model_facing_fields = [f for f in llm_fields if f not in embedded_subfields]
        keys_list = ", ".join(f'"{f}"' for f in model_facing_fields)
        profile_blocks = "\n".join(
            f"=== PROFILE_{i} ===\n{p['raw_text']}" for i, p in enumerate(profiles)
        )

        header, field_blocks, footer = load_prompt_parts()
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
        log.error("Failed to build extraction prompt", exc_info=True)
        return ""

def extract_json_array(raw: str) -> Optional[str]:
    """Parse json array from raw model response, return None if not found or malformed."""
    start = raw.find("[") # find the first '[' in the raw string
    
    # return None if there is no [ (raw string is malformed)
    if start == -1:
        return None
    depth = 0
    
    in_string = False
    escape = False
    # above 2 vars guarantee that we dont count [ or ] inside a string as a real bracket
    
    # loop thru raw string starting from the first [ to find the matching ]
    for i in range(start, len(raw)):
        character = raw[i]
        if escape:
            escape = False
            continue
        if character == "\\": # check for \, the first \ is the escape char
            escape = True # continue to next char, dont count [ ] in string wrapped by \'s
            continue
        if character == '"':
            in_string = not in_string # True if faced with an opening quote, False if faced with a closing quote
            continue # continue to next char, dont count [ ] inside a string
        if in_string:
            continue
        
        # only count [ ] if we have passed the above checks, meaning we are not inside a string
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth == 0: # have found the final closing bracket (the one that matches the first [), return the json array string
                return raw[start:i + 1]
    return None
'''
example:
[
  {
    "mảng_con": [1, 2],
    "bẫy_ngoặc": "Ký tự ] này rất nguy hiểm",
    "bẫy_nháy": "Sếp bảo: \"Nhớ làm [gấp] nha\""
  }
]
'''


def strip_thinking_block(raw: str) -> str:
    """Remove <think>...</think> reasoning block before JSON extraction."""
    return re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()

def parse_relevance_response(raw_response: str, expected_len: int, check_job_relevance: bool, log: logging.Logger) -> Optional[list[dict]]:
    if not raw_response or not raw_response.strip():
        log.error("Relevance response is empty")
        return None
    cleaned = strip_thinking_block(raw_response)
    json_str = extract_json_array(cleaned)
    if not json_str:
        log.error("Relevance response does not contain a valid JSON array")
        return None
    try:
        parsed = json.loads(json_str)
    except json.JSONDecodeError:
        log.error("Relevance response JSON is malformed", exc_info=True)
        return None
    if len(parsed) != expected_len:
        log.error(f"Relevance response length {len(parsed)} does not match expected {expected_len}")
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

def unpack_skill_objects(raw_skills) -> tuple[list, list, list]:
    """Take raw skills array from model response and unpack into 3 flat arrays: names, categories, proficiencies; clean them also."""
    names, categories, proficiencies = [], [], []
    
    MAX_NAME_LENGTH = 50 
    MAX_CAT_LENGTH = 50
    WEIRD_CHAR_PATTERN = re.compile(r'[^a-zA-Z0-9\s\.,\-+#&]') # only allow letters, numbers, whitespace, and some common special characters
    
    for item in raw_skills or []: # or [] to handle None case, it lets the loop run thru [] so that it doesnt break if raw_skills is None
        if isinstance(item, dict):
            name = item.get("name")
            if not name:
                continue
            
            name_str = str(name).strip()
            cat_str = str(item.get("category") or "Uncategorized / Others").strip()
            prof_str = str(item.get("proficiency") or item.get("proficiency_level") or "Not Mentioned").strip()
            
            if len(name_str) > MAX_NAME_LENGTH or len(cat_str) > MAX_CAT_LENGTH:
                continue 
                
            if WEIRD_CHAR_PATTERN.search(name_str):
                continue
            
            names.append(name_str)
            categories.append(cat_str)
            proficiencies.append(prof_str)
        
        # deal with model returning list of only skill name, e.g ["Python", "SQL", "Giao tiếp"]
        elif isinstance(item, str) and item.strip():
            name_str = item.strip()
            
            if len(name_str) > MAX_NAME_LENGTH or WEIRD_CHAR_PATTERN.search(name_str):
                continue
            
            names.append(name_str)
            categories.append("Uncategorized / Others")
            proficiencies.append("Not Mentioned")
                    
    return names, categories, proficiencies
'''
[
  {
    "name": "Python",
    "category": "Data Engineering",
    "proficiency": "Senior"
  },
  {
    "name": "Giao tiếp tiếng Anh",
    "category": "Soft Skills",
    "proficiency": "Intermediate"
  },
  {
    "name": "Quản lý dự án Agile",
    "category": "Management",
    "proficiency": "Not Mentioned"
  }
]


(
  ["Python", "Giao tiếp tiếng Anh", "Quản lý dự án Agile"],       # names
  ["Data Engineering", "Soft Skills", "Management"],              # categories
  ["Senior", "Intermediate", "Not Mentioned"]                     # proficiencies
)
'''

def unpack_single_industry(raw_industry) -> tuple[str | None, str | None]:
    WEIRD_CHAR_PATTERN = re.compile(r'[^a-zA-Z0-9\s\.,\-+#&]')
    
    if isinstance(raw_industry, dict):
        name = raw_industry.get("name")
        if not name:
            return None, None
        
        name_str = WEIRD_CHAR_PATTERN.sub('', str(name)).strip()
        cat_str = str(raw_industry.get("category") or "Uncategorized").strip()
        
        if not name_str:
            return None, None
            
        return name_str, cat_str
        
    elif isinstance(raw_industry, str) and raw_industry.strip():
        name_str = WEIRD_CHAR_PATTERN.sub('', raw_industry).strip()
        if not name_str:
            return None, None
            
        return name_str, "Uncategorized"
        
    return None, None

def empty_result(llm_fields: list[str]) -> dict:
    """Return a dict with all llm_fields as keys and None as values, used to initialize a result dict for each profile."""
    return {field: None for field in llm_fields}


def parse_extract_response(raw: str, expected_len: int, llm_fields: list[str], log: logging.Logger) -> Tuple[Optional[list[dict]], Optional[Literal['empty', 'invalid', 'malformed']]]:
    if not raw or not raw.strip():
        error = 'empty'
        return None, error
    json_str = extract_json_array(raw)
    if not json_str: # check if json_str is NOT None or 0 or empty data structure: "" / [] / {}
        error = 'invalid'
        return None, error
    try:
        response_json = json.loads(json_str)
    except json.JSONDecodeError:
        error = 'malformed'
        return None, error
    if len(response_json) != expected_len:
        response_json = response_json[:expected_len]  # truncate to expected length
        log.warning(f"Extract response length {len(response_json)} does not match expected {expected_len}, truncated to {expected_len}")

    results = []
    for item in response_json:
        result = empty_result(llm_fields)
        for key in item:
            if key in result:
                result[key] = item[key]
        result["error_log"] = None

        if "skills" in result:
            names, categories, proficiencies = unpack_skill_objects(result.get("skills"))
            result["skills"] = names
            result["skill_category"] = categories
            result["proficiency_level"] = proficiencies

        if "industry" in result:
            name, category = unpack_single_industry(result.get("industry"))
            result["industry"] = name
            result["industry_category"] = category

        results.append(result)
    return results, None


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
    if isinstance(resolve_result, (tuple, list)): # check if resolve_result's type is either tuple or list
        canonical = resolve_result[0] if len(resolve_result) >= 1 else None
        return canonical, fallback_category
    return resolve_result, fallback_category

 
def _as_list(value):
    """Coerce a raw column value into a plain Python list.
    Handles None, NaN/pd.NA, numpy arrays, and existing lists/tuples safely
    (avoids `value or []`, which raises ValueError on multi-element arrays)."""
    if value is None:
        return []
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (list, tuple)):
        return list(value)
    try:
        if pd.isna(value):
            return []
    except (TypeError, ValueError):
        pass
    return [value] 
 
 
def resolve_result_taxonomy(result: dict, skills_store, industries_store, log: logging.Logger) -> dict:
    """Resolve a single raw extraction result's skills array and single industry
    against the local TaxonomyStore instances, in place logic returning a new dict."""
    
    # process skill taxonomy
    skills_raw = _as_list(result.get("skills"))
    cats_raw = _as_list(result.get("skill_category"))
    profs_raw = _as_list(result.get("proficiency_level"))

    resolved_skills, resolved_cats, resolved_profs = [], [], []
    for skill, cat, prof in zip(skills_raw, cats_raw, profs_raw):
        try:
            canonical, resolved_cat = unpack_taxonomy_resolve(
                skills_store.resolve(skill, cat), fallback_category=cat,
            )
        except Exception as e:
            log.warning(f"Skill taxonomy resolve failed for '{skill}': {e}, keeping raw value")
            canonical, resolved_cat = skill, cat
        if canonical:
            resolved_skills.append(canonical)
            resolved_cats.append(resolved_cat)
            resolved_profs.append(prof)

    if "skills" in result:
        result["skills"] = resolved_skills
        result["skill_category"] = resolved_cats
        result["proficiency_level"] = resolved_profs
        
        log.info(f"Skill taxonomy resolve successful for '{resolved_skills}'")

    # process industry taxonomy
    ind_raw = result.get("industry")
    ind_cat_raw = result.get("industry_category")

    if ind_raw and not (isinstance(ind_raw, float) and pd.isna(ind_raw)):
        try:
            canonical, resolved_cat = unpack_taxonomy_resolve(
                industries_store.resolve(ind_raw, ind_cat_raw), fallback_category=ind_cat_raw,
            )
        except Exception as e:
            log.warning(f"Industry taxonomy resolve failed for '{ind_raw}': {e}, keeping raw value")
            canonical, resolved_cat = ind_raw, ind_cat_raw
        
        result["industry"] = canonical
        result["industry_category"] = resolved_cat
        log.info(f"Industry taxonomy resolve successful for '{ind_raw}'")

    return result


enum_lists = {
    "employment_type": employment_type_enum,
    "seniority_level": seniority_level_enum,
    "education_level": education_level_enum,
    "work_type": work_type_enum,
    "salary_currency": salary_currency_enum,
    "salary_unit_text": salary_unit_enum,
    "city_name": city_name_enum,
    "skill_category": skill_category_enum,
    "proficiency_level": skill_proficiency_enum,
    "keyword": keyword_enum,
    "industry_category": industry_category_enum,
}

fallbacks = {
    "keyword": "Others",
    "industry_category": "Uncategorized / Others",
    "skill_category": "Uncategorized / Others",
    "proficiency_level": "Not Mentioned",
    'employment_type': "Full-time",
    'seniority_level': "Mid Level",
    'education_level': "Bachelor's Degree",
    'work_type': "On-site",
}

# normalize string to lowercase
def _normalize(value):
    value = unicodedata.normalize("NFD", str(value).strip().lower().replace("đ", "d"))
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    return " ".join(value.split())

# stores alll normalized values for each enum column, mapping to the original value
enum_indexes = {
    column: {_normalize(value): value for value in values}
    for column, values in enum_lists.items()
}
'''
{
    "city_name": {
        "da nang": "Da Nang",
        "ho chi minh city": "Ho Chi Minh City",
    }
}
'''

def _resolve_single_value(column, value,  use_fallback=True):
    '''resolves a single value for a given enum column, returns the original value if found, otherwise returns None, fuzzy-matched value, or fallback value if defined'''
    if value is None or pd.isna(value):
        return fallbacks.get(column) if use_fallback else None

    normalized = _normalize(value)
    enum_index = enum_indexes[column]

    if normalized in enum_index:
        return enum_index[normalized]

    if column == "city_name" and normalized in WARD_DISTRICT_TO_CITY:
        return WARD_DISTRICT_TO_CITY[normalized]

    # perform fuzzy matching
    match = difflib.get_close_matches(normalized, enum_index, n=1, cutoff=0.9)
    if match:
        return enum_index[match[0]]
    
    return fallbacks.get(column) if use_fallback else None


def enum_resolver(df):
    '''Resolve enum columns in the DataFrame to their canonical values, using normalization and fuzzy matching. Returns a new DataFrame with resolved values.'''
    df = df.copy()

    # swap-pair columns
    if {"employment_type", "work_type"}.issubset(df.columns):
        swap_mask = (
            df["employment_type"].apply(lambda value: _resolve_single_value("work_type", value, use_fallback=False) is not None) # employment_type column has a value that can be resolved to work_type enum
            & df["work_type"].apply(lambda value: _resolve_single_value("employment_type", value, use_fallback=False) is not None) # work_type column has a value that can be resolved to employment_type enum
        )
        df.loc[swap_mask, ["employment_type", "work_type"]] = (
            df.loc[swap_mask, ["work_type", "employment_type"]].to_numpy()
        )

    for column in enum_lists:
        if column == "city_name":
            df[column] = df[column].apply(
                lambda values: [
                    resolved # final value to be added in the list
                    for value in values
                    if (resolved := _resolve_single_value(column, value)) is not None # := operator assigns the result of _resolve_single_value to resolved and checks if it's not None
                ]
            )
            '''
            result = []
            for value in values:
                resolved = _resolve_single_value(column, value)

                if resolved is not None:
                    result.append(resolved)
            '''
        elif column in {"skill_category", "proficiency_level"}:
            df[column] = df[column].apply(
                lambda values: [_resolve_single_value(column, value) for value in values]
            )
        else:
            df[column] = df[column].apply(lambda value: _resolve_single_value(column, value))

    return df