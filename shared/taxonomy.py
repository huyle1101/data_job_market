"""
taxonomy.py
============
Alias-aware canonical taxonomy for skills / industries.

Replaces the old approach of a flat CANONICAL_SKILLS set / CANONICAL_INDUSTRIES
list matched by pure string equality (see config.py's old `+=` history). Each
canonical term now lives in a JSON file shaped like:

    {
      "<stable_id>": {
        "canonical": "Power BI",
        "category": "BI And Visualization",      # null allowed (esp. for industries)
        "status": "confirmed" | "pending_review",
        "aliases": ["powerbi", "power-bi", "power bi desktop", ...],
        "note": null
      },
      ...
    }

TaxonomyStore exposes a 2-tier resolver:
  1. exact match against canonical name or any known alias (normalized)
  2. fuzzy match (rapidfuzz) above a high-confidence threshold -> auto-merge,
     and the new surface form is *learned* as an alias so next time it's Tier 1
  3. otherwise: genuinely new term -> registered with status="pending_review"
     (a borderline fuzzy score is kept as a `note` hint instead of being
     silently merged, so the periodic reconciliation job has something to
     look at)

This intentionally moves "is this the same skill as X" out of the LLM's
hands (which would otherwise have to recall the exact canonical spelling out
of a 400+ item list on every single batch, and drifts) and into deterministic,
auditable code.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

try:
    from rapidfuzz import fuzz, process
    _HAS_RAPIDFUZZ = True
except ImportError:  # pragma: no cover - degrade gracefully without the dep
    _HAS_RAPIDFUZZ = False

# normalize entry before
def normalize_key(value: str) -> str:
    if not value:
        return ""
    s = str(value).replace("đ", "d").replace("Đ", "D") # d and đ need special processing logic due to unicodedata's essence 
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)) # strip off punctuation using unicodedata.combining
    s = s.lower().strip()
    s = re.sub(r"[^\w\s]", " ", s) # delete characters that are not alphanumeric/whitespaces
    s = re.sub(r"\s+", " ", s).strip() # collapse consecutive whitespaces into 1
    return s


@dataclass # help define a class faster
class TaxonomyEntry:
    id: str
    canonical: str
    category: Optional[str] = None
    status: str = "confirmed"          # "confirmed" | "pending_review"
    aliases: list[str] = field(default_factory=list)
    note: Optional[str] = None         # e.g. "maybe dup of 'Hadoop' (score=87)"
    occurrence_count: int = 0          # times resolve() has produced this entry
    # while it was still pending_review. Not incremented once confirmed —
    # at that point the count has done its job and confirmed entries don't
    # need to keep growing an unbounded counter forever.

    def to_dict(self) -> dict:
        return {
            "canonical": self.canonical,
            "category": self.category,
            "status": self.status,
            "aliases": self.aliases,
            "note": self.note,
            "occurrence_count": self.occurrence_count,
        }

    # works without initiating an object
    @staticmethod
    def from_dict(sid: str, d: dict) -> "TaxonomyEntry":
        return TaxonomyEntry(
            id=sid,
            canonical=d["canonical"],
            category=d.get("category"),
            status=d.get("status", "confirmed"),
            aliases=list(d.get("aliases", [])),
            note=d.get("note"),
            occurrence_count=d.get("occurrence_count", 0),
        )


class TaxonomyStore:
    """Generic alias-aware canonical store. One instance per taxonomy
    (skills, industries, ...)."""

    FUZZY_AUTO_MERGE_THRESHOLD = 90 # if an entry has fuzzy score above this threshold, it gets merged automatically
    FUZZY_REVIEW_THRESHOLD = 80 # below this: treat as genuinely new (no hint)
    MIN_FUZZY_LEN = 6                 
    # chars (normalized). Below this, fuzzy
    # scoring on short strings is unreliable — e.g. WRatio("R", "Ruby") = 90,
    # WRatio("Go", "Django") = 90, purely from sharing 1-2 letters. Short
    # abbreviation-style terms (R, Go, BA, SQL, Git...) must be resolved via
    # an exact alias instead of fuzzy guessing.

    MIN_OCCURRENCES_TO_PROMOTE = 50
    # a pending_review term with no strong
    # fuzzy match gets auto-confirmed once it's been independently produced
    # by the LLM this many times. Counts resolve() calls, not distinct job
    # postings — a posting listing the same term multiple times (e.g. several
    # "Domain Knowledge" entries) contributes multiple counts. Set high on
    # purpose to compensate for that, per project decision to skip per-posting
    # dedup in exchange for a simpler counter.

    def __init__(self, path: Optional[str] = None, seed: Optional[dict] = None):
        self.path = path
        self.entries: dict[str, TaxonomyEntry] = {}
        self._alias_index: dict[str, str] = {}   # normalized alias/canonical -> id
        self.has_changes = False # check if there are any changes to the taxonomy

        if path and os.path.exists(path):
            self.load(path)
        elif seed:
            self.load_dict(seed)
        self.rebuild_index()


    def load(self, path: str):
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        self.load_dict(raw)

    def load_dict(self, raw: dict):
        for sid, e in raw.items():
            self.entries[sid] = TaxonomyEntry.from_dict(sid, e)
    
    # delete old indices and use normalized name as new indices
    def rebuild_index(self):
        self._alias_index.clear()
        for sid, e in self.entries.items():
            self._alias_index[normalize_key(e.canonical)] = sid
            for a in e.aliases:
                self._alias_index[normalize_key(a)] = sid

    def save(self, path: Optional[str] = None):
        target = path or self.path
        if not target:
            return
        out_dir = os.path.dirname(target) # get dirname
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        out = {sid: e.to_dict() for sid, e in sorted(self.entries.items())}
        with open(target, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        self.has_changes = False


    # turn raw name into slug
    @staticmethod
    def slugify(name: str) -> str:
        key = normalize_key(name)
        slug = re.sub(r"\s+", "_", key).strip("_")
        return slug or "term"

    # create an id for a raw name after slugifying it
    def unique_id(self, name: str) -> str:
        base = self.slugify(name)
        sid = base
        n = 2
        while sid in self.entries:
            sid = f"{base}_{n}"
            n += 1
        return sid

    # ---------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------
    @property
    def load_all_canonical_names(self) -> list[str]:
        return sorted({e.canonical for e in self.entries.values()})


    # get canonical name with status=confirmed only
    @property
    def get_confirmed_canonical_names(self) -> list[str]:
        return sorted({
            e.canonical for e in self.entries.values()
            if str(e.status).strip().lower() == "confirmed"
        })

    def get(self, sid: str) -> Optional[TaxonomyEntry]:
        return self.entries.get(sid)

    def category_of(self, canonical_or_alias: str) -> Optional[str]:
        """Look up the stored category for a name already in the taxonomy.
        Returns None if the name isn't known or has no category assigned yet."""
        sid = self._alias_index.get(normalize_key(canonical_or_alias))
        return self.entries[sid].category if sid else None

    def set_category(self, canonical_or_alias: str, category: Optional[str]):
        """Assign a category, but only if the entry doesn't already have one —
        an existing category is treated as authoritative and is not silently
        overwritten by a later, possibly-inconsistent guess."""
        if not category:
            return
        sid = self._alias_index.get(normalize_key(canonical_or_alias))
        if sid and not self.entries[sid].category:
            self.entries[sid].category = category
            self.has_changes = True

    def add_new(self, name: str, category: Optional[str] = None,
                status: str = "pending_review", note: Optional[str] = None) -> TaxonomyEntry:
        sid = self.unique_id(name)
        entry = TaxonomyEntry(id=sid, canonical=name.strip(), category=category,
                               status=status, note=note)
        self.entries[sid] = entry
        self._alias_index[normalize_key(entry.canonical)] = sid
        self.has_changes = True
        return entry

    def merge(self, absorb_id: str, into_id: str):
        """Fold `absorb_id` into `into_id` as an alias. Used by the periodic
        reconciliation job (LLM-assisted) to clean up the pending_review tail."""
        if absorb_id == into_id or absorb_id not in self.entries or into_id not in self.entries:
            return
        absorbed = self.entries.pop(absorb_id)
        target = self.entries[into_id]
        for a in [absorbed.canonical, *absorbed.aliases]:
            if normalize_key(a) not in {normalize_key(x) for x in target.aliases}:
                target.aliases.append(a)
        self.has_changes = True
        self.rebuild_index()

    def promote_frequent_pending(self, min_occurrences: Optional[int] = None) -> list[TaxonomyEntry]:
        """Auto-confirm pending_review entries that have proven themselves by
        showing up often enough on their own, independent of the fuzzy-match
        auto-merge path in resolve().

        This is the second half of the triage: entries with a strong fuzzy
        match get merged as aliases immediately in resolve() (see
        FUZZY_AUTO_MERGE_THRESHOLD); entries with no strong match instead
        accumulate occurrence_count over repeated pipeline runs, and once a
        term clears `min_occurrences` here it's treated as real rather than
        noise/a one-off typo, and promoted to "confirmed" without a human
        having to review it individually.

        Intended to be called periodically by a separate reconciliation job
        (not from the per-run Kaggle extraction pipeline, which only reads
        confirmed entries and treats the taxonomy file as read-only).

        Returns the list of entries that were promoted, for logging/audit —
        callers should still persist the change with save() afterwards.
        """
        threshold = min_occurrences if min_occurrences is not None else self.MIN_OCCURRENCES_TO_PROMOTE
        promoted = []
        for entry in self.entries.values():
            if entry.status == "pending_review" and entry.occurrence_count >= threshold:
                entry.status = "confirmed"
                promoted.append(entry)
        if promoted:
            self.has_changes = True
        return promoted

    def resolve(self, raw: str, category_hint: Optional[str] = None) -> tuple[str, bool, str]:
        """Resolve a raw LLM-extracted term against the taxonomy.

        Returns (canonical_name, is_new, match_tier) where match_tier is one
        of "exact", "fuzzy", "new".
        """
        if not raw or not str(raw).strip():
            return raw, False, "exact"

        raw = str(raw).strip()
        key = normalize_key(raw)
        if not key:
            return raw, False, "exact"

        # Tier 1 — exact match against canonical name or a known alias
        sid = self._alias_index.get(key)
        if sid is not None:
            entry = self.entries[sid]
            if entry.status == "pending_review":
                entry.occurrence_count += 1
                self.has_changes = True
            return entry.canonical, False, "exact"

        # Tier 2 — fuzzy match. WRatio (rapidfuzz's blended scorer) was picked
        # over plain token_sort/token_set after calibrating against real
        # near-duplicates from this project's data: it catches concatenation
        # variants ("powerbi" vs "Power BI" -> 93) without the false-positive
        # risk of token_set_ratio, which scores ANY single-word-subset pair
        # (e.g. "Microsoft" vs "Microsoft Office") as a perfect 100.
        if _HAS_RAPIDFUZZ and self._alias_index and len(key) >= self.MIN_FUZZY_LEN:
            candidates = [k for k in self._alias_index if len(k) >= self.MIN_FUZZY_LEN]
            match = process.extractOne(
                key, candidates, scorer=fuzz.WRatio
            )
            if match is not None:
                matched_key, score, _ = match
                sid = self._alias_index[matched_key]
                entry = self.entries[sid]

                if score >= self.FUZZY_AUTO_MERGE_THRESHOLD:
                    # Confident enough to auto-merge AND learn this surface
                    # form so next time it resolves at Tier 1.
                    if key not in {normalize_key(a) for a in entry.aliases}:
                        entry.aliases.append(raw)
                        self._alias_index[key] = sid
                        self.has_changes = True
                    if entry.status == "pending_review":
                        entry.occurrence_count += 1
                        self.has_changes = True
                    return entry.canonical, False, "fuzzy"

                if score >= self.FUZZY_REVIEW_THRESHOLD:
                    # Ambiguous — don't silently merge two possibly-different
                    # things. Register as new but leave a breadcrumb for the
                    # periodic reconciliation job / human review.
                    note = f"maybe dup of '{entry.canonical}' (score={score:.0f})"
                    new_entry = self.add_new(raw, category=category_hint,
                                              status="pending_review", note=note)
                    new_entry.occurrence_count = 1
                    self._alias_index[key] = new_entry.id
                    return new_entry.canonical, True, "new"

        # Tier 3 — genuinely new
        entry = self.add_new(raw, category=category_hint, status="pending_review")
        entry.occurrence_count = 1
        self._alias_index[key] = entry.id
        return entry.canonical, True, "new"

    @property
    def dirty(self) -> bool:
        return self.has_changes

    def __len__(self):
        return len(self.entries)

def load_confirmed_canonical_names(path: str) -> list[str]:
    """Load only canonical names whose taxonomy status is confirmed.

    This small helper is useful for prompt construction code that does not
    instantiate TaxonomyStore directly. It keeps the full taxonomy file intact
    for post-processing/resolution, but returns only reviewed terms for the LLM
    prompt.
    """
    store = TaxonomyStore(path=path)
    return store.get_confirmed_canonical_names