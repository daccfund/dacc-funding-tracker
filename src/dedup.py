"""
Deduplication Engine

Resolves whether a RawCandidate matches an existing Project in the canonical
store. Rules are driven by config/dedup_rules.yaml.

Resolution outcomes:
  - EXACT_MATCH     → auto-merge into existing project
  - FUZZY_MATCH     → send to review queue
  - AUTO_MERGE      → fuzzy score above auto_merge_threshold → merge
  - NO_MATCH        → create new project record

Usage:
    engine = DedupEngine(existing_projects)
    result = engine.resolve(candidate)
    # result.outcome in ["exact_match", "fuzzy_match", "auto_merge", "no_match"]
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from .models import Project, RawCandidate, ReviewItem, ReviewStatus

CONFIG_DIR = Path(__file__).parent.parent / "config"


def _load_rules() -> dict:
    with open(CONFIG_DIR / "dedup_rules.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _normalize_github(url: Optional[str]) -> Optional[str]:
    """Extract 'owner/repo' or 'owner' from a GitHub URL."""
    if not url:
        return None
    url = url.lower().rstrip("/")
    url = re.sub(r"^https?://(www\.)?github\.com/", "", url)
    parts = url.split("/")
    return parts[0] if parts else None  # just the org/owner


def _normalize_domain(url: Optional[str]) -> Optional[str]:
    """Extract root domain from a URL."""
    if not url:
        return None
    try:
        parsed = urllib.parse.urlparse(url if "://" in url else "https://" + url)
        host = parsed.netloc or parsed.path
        host = re.sub(r"^www\.", "", host.lower())
        # Strip port
        host = host.split(":")[0]
        return host or None
    except Exception:
        return None


def _normalize_contract(address: Optional[str]) -> Optional[str]:
    if not address:
        return None
    return address.lower()


def _extract_canonical_keys(obj) -> dict:
    """Extract the normalized dedup key fields from a Project, Grantee, or RawCandidate."""
    if isinstance(obj, RawCandidate):
        github = _normalize_github(obj.raw_github)
        domain = _normalize_domain(obj.raw_website)
    else:  # Project or Grantee — both have .github and .website
        github = _normalize_github(obj.github)
        domain = _normalize_domain(obj.website)
    return {"github_org": github, "domain": domain, "contract_address": None}


def _fuzzy_score(a: str, b: str) -> float:
    """Token-set ratio similarity (0-100). Falls back to simple overlap if rapidfuzz unavailable."""
    try:
        from rapidfuzz.fuzz import token_set_ratio
        return token_set_ratio(a, b)
    except ImportError:
        # Simple fallback: word overlap ratio
        a_words = set(a.lower().split())
        b_words = set(b.lower().split())
        if not a_words or not b_words:
            return 0.0
        overlap = len(a_words & b_words)
        return 100.0 * overlap / max(len(a_words), len(b_words))


@dataclass
class DeduplicationResult:
    outcome: str                        # exact_match | auto_merge | fuzzy_match | no_match
    matched_project_id: Optional[str]
    match_score: Optional[float]
    review_item: Optional[ReviewItem]   # populated for fuzzy_match


class DedupEngine:
    """
    Checks a RawCandidate against a list of existing Projects.
    Load once per pipeline run; pass all existing projects at init.
    """

    def __init__(self, existing_projects: list):  # accepts Project or Grantee
        self.rules = _load_rules()
        # Build lookup indexes for O(1) exact matching
        self._github_index: dict[str, str] = {}   # normalized github → project.id
        self._domain_index: dict[str, str] = {}   # normalized domain → project.id
        self._projects: dict[str, Project] = {}   # project.id → Project

        for p in existing_projects:
            self._projects[p.id] = p
            keys = _extract_canonical_keys(p)
            if keys["github_org"]:
                self._github_index[keys["github_org"]] = p.id
            if keys["domain"]:
                self._domain_index[keys["domain"]] = p.id

    def resolve(self, candidate: RawCandidate) -> DeduplicationResult:
        cand_keys = _extract_canonical_keys(candidate)

        # ── Exact match ──────────────────────────────────────────────────────
        for key_field, index in [
            ("github_org", self._github_index),
            ("domain", self._domain_index),
        ]:
            val = cand_keys.get(key_field)
            if val and val in index:
                return DeduplicationResult(
                    outcome="exact_match",
                    matched_project_id=index[val],
                    match_score=100.0,
                    review_item=None,
                )

        # ── Fuzzy match ───────────────────────────────────────────────────────
        fuzzy_cfg = self.rules.get("matching", {}).get("fuzzy_match", {})
        threshold = fuzzy_cfg.get("threshold", 85)
        auto_threshold = fuzzy_cfg.get("auto_merge_threshold", 95)

        best_score = 0.0
        best_id: Optional[str] = None

        for project in self._projects.values():
            # Weighted name + founders score
            name_score = _fuzzy_score(candidate.raw_name, project.name)

            weights = {f["field"]: f["weight"] for f in fuzzy_cfg.get("fields", [])}
            name_weight = weights.get("name", 0.7)
            founder_weight = weights.get("founders", 0.3)

            if candidate.raw_founders and project.founders:
                founder_score = max(
                    _fuzzy_score(f1, f2)
                    for f1 in candidate.raw_founders
                    for f2 in project.founders
                )
                combined = name_score * name_weight + founder_score * founder_weight
            else:
                # No founder data on either side — normalize so name carries full weight
                combined = name_score
            if combined > best_score:
                best_score = combined
                best_id = project.id

        if best_score >= auto_threshold and best_id:
            return DeduplicationResult(
                outcome="auto_merge",
                matched_project_id=best_id,
                match_score=best_score,
                review_item=None,
            )

        if best_score >= threshold and best_id:
            import uuid
            review = ReviewItem(
                id=str(uuid.uuid4()),
                reason="dedup_fuzzy_match",
                candidate=candidate,
                candidate_project=None,
                match_candidate_id=best_id,
                match_score=best_score,
            )
            return DeduplicationResult(
                outcome="fuzzy_match",
                matched_project_id=best_id,
                match_score=best_score,
                review_item=review,
            )

        return DeduplicationResult(
            outcome="no_match",
            matched_project_id=None,
            match_score=None,
            review_item=None,
        )

    def merge_round(self, project: Project, candidate: RawCandidate) -> None:
        """
        Merge a new investment round from a candidate into an existing project.
        Adds the round only if it doesn't already exist (dedup by type+date+amount).
        Adds source if not already present.
        """
        from .models import InvestmentRound
        from .adapters.base import normalize_round_type, parse_amount_usd

        round_rules = self.rules.get("rounds_dedup", {})
        date_fuzzy_days = round_rules.get("date_fuzzy_days", 30)
        amount_fuzzy_pct = round_rules.get("amount_fuzzy_pct", 5) / 100

        new_round = InvestmentRound(
            round_type=normalize_round_type(candidate.raw_round_type),
            date=candidate.raw_date,
            amount_usd=candidate.raw_amount_usd or parse_amount_usd(candidate.raw_amount),
            amount_disclosed=candidate.raw_amount_usd is not None or candidate.raw_amount is not None,
            lead_investors=candidate.raw_investors[:1] if candidate.raw_investors else [],
            co_investors=candidate.raw_investors[1:] if len(candidate.raw_investors) > 1 else [],
            source_url=candidate.source_url,
        )

        for existing in project.rounds:
            if existing.round_type != new_round.round_type:
                continue
            # Date proximity check
            if existing.date and new_round.date:
                try:
                    from datetime import date as dt
                    d1 = dt.fromisoformat(existing.date)
                    d2 = dt.fromisoformat(new_round.date)
                    if abs((d1 - d2).days) > date_fuzzy_days:
                        continue
                except ValueError:
                    pass
            # Amount proximity check
            if existing.amount_usd and new_round.amount_usd:
                diff = abs(existing.amount_usd - new_round.amount_usd) / max(existing.amount_usd, 1)
                if diff > amount_fuzzy_pct:
                    continue
            # Match found — don't add duplicate; update source only
            if candidate.source_id not in project.sources:
                project.sources.append(candidate.source_id)
            return

        # No duplicate found — add the round
        project.rounds.append(new_round)
        if candidate.source_id not in project.sources:
            project.sources.append(candidate.source_id)

    def add_to_index(self, project) -> None:
        """Register a newly created project/grantee in the lookup indexes."""
        self._projects[project.id] = project
        keys = _extract_canonical_keys(project)
        if keys["github_org"]:
            self._github_index[keys["github_org"]] = project.id
        if keys["domain"]:
            self._domain_index[keys["domain"]] = project.id
