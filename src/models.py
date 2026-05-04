"""
Data models for the d/acc funding tracker.

All fields and enums are derived from config/taxonomy.yaml and
config/investment_types.yaml. The models here are structural — they
define shape, not values. Update config files to add sectors, primitives,
or investment types without touching this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Optional


class DAccFlag(str, Enum):
    STRONG = "strong"
    PARTIAL = "partial"
    ADJACENT = "adjacent"
    BORDERLINE = "borderline"
    UNCLASSIFIED = "unclassified"


class ReviewStatus(str, Enum):
    AUTO_CLASSIFIED = "auto_classified"
    ANALYST_REVIEWED = "analyst_reviewed"
    COMMUNITY_SUBMITTED = "community_submitted"
    PENDING_REVIEW = "pending_review"
    REJECTED = "rejected"


class ProjectStage(str, Enum):
    IDEA = "idea"
    PROTOTYPE = "prototype"
    MVP = "mvp"
    GROWTH = "growth"
    MATURE = "mature"
    UNKNOWN = "unknown"


# ── New enums for the normalized three-level model ───────────────────────────

class GranteeType(str, Enum):
    STARTUP = "startup"
    RESEARCH_GROUP = "research_group"
    PROTOCOL = "protocol"
    INDIVIDUAL = "individual"
    DAO = "dao"
    NONPROFIT = "nonprofit"
    OTHER = "other"


class FunderType(str, Enum):
    FOUNDATION = "foundation"
    PROTOCOL_TREASURY = "protocol_treasury"
    VC_FUND = "vc_fund"
    DAO = "dao"
    GOVERNMENT = "government"
    ACCELERATOR = "accelerator"
    CORPORATE = "corporate"
    INDIVIDUAL = "individual"
    OTHER = "other"


class GrantCadence(str, Enum):
    ONE_TIME = "one_time"
    RECURRING_COHORT = "recurring_cohort"   # Gitcoin GG rounds, Shift Grants rounds
    ONGOING = "ongoing"                      # EF ESP — always-open rolling program
    RETROACTIVE = "retroactive"              # Optimism RPGF
    QUADRATIC = "quadratic"                  # Gitcoin QF specifically


class InvestmentConfidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class FourDsScore:
    """Scores for the four dimensions of the d/acc rubric (0–3 each)."""
    defensive: int = 1
    decentralized: int = 1
    democratic: int = 1
    differential: int = 1
    defensive_justification: str = ""
    decentralized_justification: str = ""
    democratic_justification: str = ""
    differential_justification: str = ""

    @property
    def total(self) -> int:
        return self.defensive + self.decentralized + self.democratic + self.differential

    @property
    def has_zero(self) -> bool:
        return any(s == 0 for s in [self.defensive, self.decentralized, self.democratic, self.differential])

    def to_dict(self) -> dict:
        return {
            "defensive": self.defensive,
            "decentralized": self.decentralized,
            "democratic": self.democratic,
            "differential": self.differential,
            "defensive_justification": self.defensive_justification,
            "decentralized_justification": self.decentralized_justification,
            "democratic_justification": self.democratic_justification,
            "differential_justification": self.differential_justification,
            "total": self.total,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "FourDsScore":
        return cls(
            defensive=d.get("defensive", 1),
            decentralized=d.get("decentralized", 1),
            democratic=d.get("democratic", 1),
            differential=d.get("differential", 1),
            defensive_justification=d.get("defensive_justification", ""),
            decentralized_justification=d.get("decentralized_justification", ""),
            democratic_justification=d.get("democratic_justification", ""),
            differential_justification=d.get("differential_justification", ""),
        )


@dataclass
class InvestmentRound:
    """A single funding event linked to a project."""
    round_type: str                          # ID from investment_types.yaml
    date: Optional[str] = None              # ISO date string YYYY-MM-DD
    amount_usd: Optional[float] = None
    amount_disclosed: bool = True
    lead_investors: list[str] = field(default_factory=list)
    co_investors: list[str] = field(default_factory=list)
    source_url: Optional[str] = None
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "round_type": self.round_type,
            "date": self.date,
            "amount_usd": self.amount_usd,
            "amount_disclosed": self.amount_disclosed,
            "lead_investors": self.lead_investors,
            "co_investors": self.co_investors,
            "source_url": self.source_url,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "InvestmentRound":
        return cls(
            round_type=d.get("round_type", "unknown"),
            date=d.get("date"),
            amount_usd=d.get("amount_usd"),
            amount_disclosed=d.get("amount_disclosed", True),
            lead_investors=d.get("lead_investors", []),
            co_investors=d.get("co_investors", []),
            source_url=d.get("source_url"),
            notes=d.get("notes", ""),
        )


@dataclass
class Project:
    """
    Canonical investment record. One project; may have multiple rounds.
    ID is the canonical identifier (github_org, domain, or generated slug).
    """
    id: str
    name: str
    description: str = ""

    # Contact & discovery
    website: Optional[str] = None
    github: Optional[str] = None
    twitter: Optional[str] = None

    # Factual metadata
    founded_year: Optional[int] = None
    open_source: Optional[bool] = None
    stage: str = ProjectStage.UNKNOWN.value
    ecosystem: list[str] = field(default_factory=list)       # e.g. ["ethereum", "solana"]
    geographic_focus: list[str] = field(default_factory=list) # e.g. ["global", "apac"]
    founders: list[str] = field(default_factory=list)
    key_team: list[dict] = field(default_factory=list)        # [{name, role}]

    # d/acc classification
    quadrant: Optional[str] = None          # ID from taxonomy.yaml quadrants
    sectors: list[str] = field(default_factory=list)    # IDs from taxonomy.yaml sectors
    primitives: list[str] = field(default_factory=list) # IDs from taxonomy.yaml primitives
    four_ds: Optional[FourDsScore] = None
    dacc_score: int = 0                     # computed: four_ds.total
    dacc_flag: str = DAccFlag.UNCLASSIFIED.value
    classification_notes: str = ""
    ambiguity_flags: list[str] = field(default_factory=list)

    # Investment history
    rounds: list[InvestmentRound] = field(default_factory=list)

    # Provenance & tracking
    sources: list[str] = field(default_factory=list)    # source IDs from sources.yaml
    review_status: str = ReviewStatus.PENDING_REVIEW.value
    analyst_notes: str = ""
    first_seen: Optional[str] = None        # ISO date string
    last_updated: Optional[str] = None      # ISO datetime string

    @property
    def total_raised_usd(self) -> Optional[float]:
        disclosed = [r.amount_usd for r in self.rounds if r.amount_disclosed and r.amount_usd]
        return sum(disclosed) if disclosed else None

    @property
    def latest_round(self) -> Optional[InvestmentRound]:
        dated = [r for r in self.rounds if r.date]
        return max(dated, key=lambda r: r.date) if dated else (self.rounds[-1] if self.rounds else None)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "website": self.website,
            "github": self.github,
            "twitter": self.twitter,
            "founded_year": self.founded_year,
            "open_source": self.open_source,
            "stage": self.stage,
            "ecosystem": self.ecosystem,
            "geographic_focus": self.geographic_focus,
            "founders": self.founders,
            "key_team": self.key_team,
            "quadrant": self.quadrant,
            "sectors": self.sectors,
            "primitives": self.primitives,
            "four_ds": self.four_ds.to_dict() if self.four_ds else None,
            "dacc_score": self.dacc_score,
            "dacc_flag": self.dacc_flag,
            "classification_notes": self.classification_notes,
            "ambiguity_flags": self.ambiguity_flags,
            "rounds": [r.to_dict() for r in self.rounds],
            "sources": self.sources,
            "review_status": self.review_status,
            "analyst_notes": self.analyst_notes,
            "first_seen": self.first_seen,
            "last_updated": self.last_updated,
            # Computed fields
            "total_raised_usd": self.total_raised_usd,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        four_ds_data = d.get("four_ds")
        four_ds = FourDsScore.from_dict(four_ds_data) if four_ds_data else None
        rounds = [InvestmentRound.from_dict(r) for r in d.get("rounds", [])]
        p = cls(
            id=d["id"],
            name=d["name"],
            description=d.get("description", ""),
            website=d.get("website"),
            github=d.get("github"),
            twitter=d.get("twitter"),
            founded_year=d.get("founded_year"),
            open_source=d.get("open_source"),
            stage=d.get("stage", ProjectStage.UNKNOWN.value),
            ecosystem=d.get("ecosystem", []),
            geographic_focus=d.get("geographic_focus", []),
            founders=d.get("founders", []),
            key_team=d.get("key_team", []),
            quadrant=d.get("quadrant"),
            sectors=d.get("sectors", []),
            primitives=d.get("primitives", []),
            four_ds=four_ds,
            dacc_score=d.get("dacc_score", 0),
            dacc_flag=d.get("dacc_flag", DAccFlag.UNCLASSIFIED.value),
            classification_notes=d.get("classification_notes", ""),
            ambiguity_flags=d.get("ambiguity_flags", []),
            rounds=rounds,
            sources=d.get("sources", []),
            review_status=d.get("review_status", ReviewStatus.PENDING_REVIEW.value),
            analyst_notes=d.get("analyst_notes", ""),
            first_seen=d.get("first_seen"),
            last_updated=d.get("last_updated"),
        )
        return p


@dataclass
class RawCandidate:
    """
    Raw record emitted by a source adapter before dedup and classification.
    All fields are optional except source_id and raw_name.
    """
    source_id: str
    source_url: str
    raw_name: str
    raw_description: str = ""
    raw_website: Optional[str] = None
    raw_github: Optional[str] = None
    raw_amount: Optional[str] = None        # raw string from source (may have $, M, etc.)
    raw_amount_usd: Optional[float] = None  # parsed USD value if available
    raw_date: Optional[str] = None          # raw date string from source
    raw_investors: list[str] = field(default_factory=list)
    raw_round_type: Optional[str] = None    # raw label from source, mapped via investment_types.yaml
    raw_founders: list[str] = field(default_factory=list)
    raw_ecosystem: list[str] = field(default_factory=list)
    raw_open_source: Optional[bool] = None
    confidence: str = "medium"              # high / medium / low
    fetched_at: Optional[str] = None        # ISO datetime

    def to_dict(self) -> dict:
        return self.__dict__


@dataclass
class ReviewItem:
    """
    An item in the review queue — either a dedup conflict or a community submission.
    """
    id: str
    reason: str                             # "dedup_fuzzy_match" | "funder_near_miss" | "community_submission" | "low_confidence"
    candidate: RawCandidate
    candidate_project: Optional[Project]    # if pre-classified
    match_candidate_id: Optional[str] = None  # ID of potential duplicate in canonical store
    match_score: Optional[float] = None
    submitted_by: Optional[str] = None      # for community submissions
    submitted_at: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    resolution: Optional[str] = None       # "approved" | "rejected" | "merged_with:{id}"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "reason": self.reason,
            "candidate": self.candidate.to_dict(),
            "candidate_project": self.candidate_project.to_dict() if self.candidate_project else None,
            "match_candidate_id": self.match_candidate_id,
            "match_score": self.match_score,
            "submitted_by": self.submitted_by,
            "submitted_at": self.submitted_at,
            "reviewed_by": self.reviewed_by,
            "reviewed_at": self.reviewed_at,
            "resolution": self.resolution,
        }


# ── Normalized three-level data model ────────────────────────────────────────
#
# Five files replace/extend the current single investments.json:
#
#   data/grantees.json        → Grantee      (entities that receive funding)
#   data/funders.json         → Funder        (entities that give funding)
#   data/grant_programs.json  → GrantProgram  (durable program brand, e.g. "EF ESP")
#   data/grant_rounds.json    → GrantProgramRound  (specific cohort, e.g. "RPGF Round 4")
#   data/investments.json     → Investment    (one funding event; join table)
#
# The existing Project class and InvestmentRound class remain for backward
# compatibility with the current pipeline until a migration script is run.
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Grantee:
    """
    An entity (startup, research group, protocol, individual, etc.) that
    receives funding. Replaces Project in the normalized model — rounds are
    removed; funding history lives in Investment records keyed by grantee_id.
    """
    id: str                                         # slug-uuid, immutable PK
    name: str
    type: str = GranteeType.OTHER.value             # GranteeType enum
    description: str = ""

    # Contact & discovery
    website: Optional[str] = None
    github: Optional[str] = None
    twitter: Optional[str] = None

    # Factual metadata
    founded_year: Optional[int] = None
    open_source: Optional[bool] = None
    stage: str = ProjectStage.UNKNOWN.value
    ecosystem: list[str] = field(default_factory=list)
    geographic_focus: list[str] = field(default_factory=list)
    founders: list[str] = field(default_factory=list)
    key_team: list[dict] = field(default_factory=list)  # [{name, role}]

    # d/acc classification (unchanged from Project)
    quadrant: Optional[str] = None
    sectors: list[str] = field(default_factory=list)
    primitives: list[str] = field(default_factory=list)
    four_ds: Optional[FourDsScore] = None
    dacc_score: int = 0
    dacc_flag: str = DAccFlag.UNCLASSIFIED.value
    classification_notes: str = ""
    ambiguity_flags: list[str] = field(default_factory=list)

    # Curation
    featured: bool = False

    # Provenance & tracking
    sources: list[str] = field(default_factory=list)   # pipeline source IDs
    review_status: str = ReviewStatus.PENDING_REVIEW.value
    analyst_notes: str = ""
    first_seen: Optional[str] = None
    last_updated: Optional[str] = None

    # total_raised_usd is NOT stored — compute via:
    #   sum(i.amount_usd for i in investments
    #       if i.grantee_id == self.id and i.amount_disclosed and i.amount_usd)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "description": self.description,
            "website": self.website,
            "github": self.github,
            "twitter": self.twitter,
            "founded_year": self.founded_year,
            "open_source": self.open_source,
            "stage": self.stage,
            "ecosystem": self.ecosystem,
            "geographic_focus": self.geographic_focus,
            "founders": self.founders,
            "key_team": self.key_team,
            "quadrant": self.quadrant,
            "sectors": self.sectors,
            "primitives": self.primitives,
            "four_ds": self.four_ds.to_dict() if self.four_ds else None,
            "dacc_score": self.dacc_score,
            "dacc_flag": self.dacc_flag,
            "classification_notes": self.classification_notes,
            "ambiguity_flags": self.ambiguity_flags,
            "featured": self.featured,
            "sources": self.sources,
            "review_status": self.review_status,
            "analyst_notes": self.analyst_notes,
            "first_seen": self.first_seen,
            "last_updated": self.last_updated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Grantee":
        four_ds_data = d.get("four_ds")
        return cls(
            id=d["id"],
            name=d["name"],
            type=d.get("type", GranteeType.OTHER.value),
            description=d.get("description", ""),
            website=d.get("website"),
            github=d.get("github"),
            twitter=d.get("twitter"),
            founded_year=d.get("founded_year"),
            open_source=d.get("open_source"),
            stage=d.get("stage", ProjectStage.UNKNOWN.value),
            ecosystem=d.get("ecosystem", []),
            geographic_focus=d.get("geographic_focus", []),
            founders=d.get("founders", []),
            key_team=d.get("key_team", []),
            quadrant=d.get("quadrant"),
            sectors=d.get("sectors", []),
            primitives=d.get("primitives", []),
            four_ds=FourDsScore.from_dict(four_ds_data) if four_ds_data else None,
            dacc_score=d.get("dacc_score", 0),
            dacc_flag=d.get("dacc_flag", DAccFlag.UNCLASSIFIED.value),
            classification_notes=d.get("classification_notes", ""),
            ambiguity_flags=d.get("ambiguity_flags", []),
            featured=d.get("featured", False),
            sources=d.get("sources", []),
            review_status=d.get("review_status", ReviewStatus.PENDING_REVIEW.value),
            analyst_notes=d.get("analyst_notes", ""),
            first_seen=d.get("first_seen"),
            last_updated=d.get("last_updated"),
        )


@dataclass
class Funder:
    """
    An entity that provides funding (foundation, VC, DAO, government, etc.).
    Replaces the raw lead_investors / co_investors strings in InvestmentRound.
    Aliases enable fuzzy matching during ingestion to resolve "EF" → "ethereum-foundation".
    """
    id: str                                         # slug PK, e.g. "ethereum-foundation"
    name: str                                       # canonical display name
    aliases: list[str] = field(default_factory=list)  # alternate names for dedup
    type: str = FunderType.OTHER.value              # FunderType enum
    website: Optional[str] = None
    twitter: Optional[str] = None
    description: str = ""
    dacc_aligned: Optional[bool] = None             # is this funder d/acc-aligned overall?
    dacc_notes: str = ""
    headquarters: Optional[str] = None              # country or city
    ecosystem_focus: list[str] = field(default_factory=list)  # e.g. ["ethereum"]
    first_seen: Optional[str] = None
    last_updated: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "aliases": self.aliases,
            "type": self.type,
            "website": self.website,
            "twitter": self.twitter,
            "description": self.description,
            "dacc_aligned": self.dacc_aligned,
            "dacc_notes": self.dacc_notes,
            "headquarters": self.headquarters,
            "ecosystem_focus": self.ecosystem_focus,
            "first_seen": self.first_seen,
            "last_updated": self.last_updated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Funder":
        return cls(
            id=d["id"],
            name=d["name"],
            aliases=d.get("aliases", []),
            type=d.get("type", FunderType.OTHER.value),
            website=d.get("website"),
            twitter=d.get("twitter"),
            description=d.get("description", ""),
            dacc_aligned=d.get("dacc_aligned"),
            dacc_notes=d.get("dacc_notes", ""),
            headquarters=d.get("headquarters"),
            ecosystem_focus=d.get("ecosystem_focus", []),
            first_seen=d.get("first_seen"),
            last_updated=d.get("last_updated"),
        )


@dataclass
class GrantProgram:
    """
    A durable funding program brand — exists across all time and all cohorts.
    Examples: "Ethereum Foundation ESP", "Optimism RPGF", "Shift Grants", "NLnet NGI Zero".
    Specific cohorts (rounds) are modeled in GrantProgramRound.
    """
    id: str                                         # slug PK, e.g. "ef-esp", "optimism-rpgf"
    name: str                                       # e.g. "Ethereum Foundation ESP"
    funder_id: str                                  # FK → Funder.id (primary funder)
    cadence: str = GrantCadence.RECURRING_COHORT.value  # GrantCadence enum
    investment_type: str = "grant_open"             # default type (investment_types.yaml ID)
    short_name: Optional[str] = None                # e.g. "EF ESP", "RPGF"
    description: str = ""
    co_funder_ids: list[str] = field(default_factory=list)   # FK → Funder.id[]
    sector_focus: list[str] = field(default_factory=list)    # taxonomy.yaml sector IDs
    ecosystem_focus: list[str] = field(default_factory=list) # e.g. ["ethereum"]
    geographic_focus: list[str] = field(default_factory=list)
    website: Optional[str] = None
    source_url: Optional[str] = None
    first_seen: Optional[str] = None
    last_updated: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "short_name": self.short_name,
            "description": self.description,
            "funder_id": self.funder_id,
            "co_funder_ids": self.co_funder_ids,
            "cadence": self.cadence,
            "investment_type": self.investment_type,
            "sector_focus": self.sector_focus,
            "ecosystem_focus": self.ecosystem_focus,
            "geographic_focus": self.geographic_focus,
            "website": self.website,
            "source_url": self.source_url,
            "first_seen": self.first_seen,
            "last_updated": self.last_updated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "GrantProgram":
        return cls(
            id=d["id"],
            name=d["name"],
            funder_id=d["funder_id"],
            cadence=d.get("cadence", GrantCadence.RECURRING_COHORT.value),
            investment_type=d.get("investment_type", "grant_open"),
            short_name=d.get("short_name"),
            description=d.get("description", ""),
            co_funder_ids=d.get("co_funder_ids", []),
            sector_focus=d.get("sector_focus", []),
            ecosystem_focus=d.get("ecosystem_focus", []),
            geographic_focus=d.get("geographic_focus", []),
            website=d.get("website"),
            source_url=d.get("source_url"),
            first_seen=d.get("first_seen"),
            last_updated=d.get("last_updated"),
        )


@dataclass
class GrantProgramRound:
    """
    A specific cohort or deployment of a GrantProgram.
    Examples: "Shift Grants Round 2", "Optimism RPGF Round 4", "Gitcoin GG24".
    Multiple Investment records point to one round (one-to-many: round → grantees).
    """
    id: str                                         # slug PK, e.g. "shift-grants-r2"
    name: str                                       # e.g. "Shift Grants Round 2"
    program_id: str                                 # FK → GrantProgram.id
    round_number: Optional[int] = None              # 1, 2, 3... for sortable ordering
    cohort_label: Optional[str] = None              # e.g. "GG24", "Genesis Cohort"
    open_date: Optional[str] = None                 # ISO date — when applications opened
    close_date: Optional[str] = None                # ISO date — when round closed
    announcement_date: Optional[str] = None         # ISO date — when recipients announced
    total_budget_usd: Optional[float] = None        # total pool for this round
    budget_disclosed: bool = True
    currency: Optional[str] = None                  # "USD"|"OP"|"ETH" for non-USD rounds
    total_budget_native: Optional[float] = None     # amount in native currency
    eligibility_notes: str = ""
    investment_type: Optional[str] = None           # overrides parent program's type if needed
    source_url: Optional[str] = None
    notes: str = ""
    first_seen: Optional[str] = None
    last_updated: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "program_id": self.program_id,
            "round_number": self.round_number,
            "cohort_label": self.cohort_label,
            "open_date": self.open_date,
            "close_date": self.close_date,
            "announcement_date": self.announcement_date,
            "total_budget_usd": self.total_budget_usd,
            "budget_disclosed": self.budget_disclosed,
            "currency": self.currency,
            "total_budget_native": self.total_budget_native,
            "eligibility_notes": self.eligibility_notes,
            "investment_type": self.investment_type,
            "source_url": self.source_url,
            "notes": self.notes,
            "first_seen": self.first_seen,
            "last_updated": self.last_updated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "GrantProgramRound":
        return cls(
            id=d["id"],
            name=d["name"],
            program_id=d["program_id"],
            round_number=d.get("round_number"),
            cohort_label=d.get("cohort_label"),
            open_date=d.get("open_date"),
            close_date=d.get("close_date"),
            announcement_date=d.get("announcement_date"),
            total_budget_usd=d.get("total_budget_usd"),
            budget_disclosed=d.get("budget_disclosed", True),
            currency=d.get("currency"),
            total_budget_native=d.get("total_budget_native"),
            eligibility_notes=d.get("eligibility_notes", ""),
            investment_type=d.get("investment_type"),
            source_url=d.get("source_url"),
            notes=d.get("notes", ""),
            first_seen=d.get("first_seen"),
            last_updated=d.get("last_updated"),
        )


@dataclass
class Investment:
    """
    A single funding event — the join table of the normalized model.
    Links one Grantee to one Funder (and optionally one GrantProgramRound).

    Replaces InvestmentRound, which was embedded inside Project.rounds[].
    Key differences:
      - id is now a UUID (rounds had no standalone identity)
      - lead_funder_id / co_funder_ids are FK refs to Funder, not raw strings
      - grant_round_id is nullable: set for named program cohorts, null for ad-hoc grants
    """
    id: str                                         # UUID PK
    grantee_id: str                                 # FK → Grantee.id
    investment_type: str                            # investment_types.yaml ID

    # Funder references (nullable to allow gradual enrichment from current data)
    lead_funder_id: Optional[str] = None            # FK → Funder.id
    co_funder_ids: list[str] = field(default_factory=list)  # FK → Funder.id[]

    # Grant program reference (nullable for ad-hoc / non-program grants)
    grant_round_id: Optional[str] = None            # FK → GrantProgramRound.id

    # Investment details
    date: Optional[str] = None                      # ISO YYYY-MM-DD or YYYY-MM
    amount_usd: Optional[float] = None
    amount_disclosed: bool = True
    currency: Optional[str] = None                  # for non-USD amounts
    amount_native: Optional[float] = None

    # Metadata
    source_url: Optional[str] = None
    notes: str = ""
    confidence: str = InvestmentConfidence.MEDIUM.value  # InvestmentConfidence enum

    # Provenance
    sources: list[str] = field(default_factory=list)   # pipeline source IDs
    first_seen: Optional[str] = None
    last_updated: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "grantee_id": self.grantee_id,
            "lead_funder_id": self.lead_funder_id,
            "co_funder_ids": self.co_funder_ids,
            "grant_round_id": self.grant_round_id,
            "investment_type": self.investment_type,
            "date": self.date,
            "amount_usd": self.amount_usd,
            "amount_disclosed": self.amount_disclosed,
            "currency": self.currency,
            "amount_native": self.amount_native,
            "source_url": self.source_url,
            "notes": self.notes,
            "confidence": self.confidence,
            "sources": self.sources,
            "first_seen": self.first_seen,
            "last_updated": self.last_updated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Investment":
        return cls(
            id=d["id"],
            grantee_id=d["grantee_id"],
            investment_type=d.get("investment_type", "unknown"),
            lead_funder_id=d.get("lead_funder_id"),
            co_funder_ids=d.get("co_funder_ids", []),
            grant_round_id=d.get("grant_round_id"),
            date=d.get("date"),
            amount_usd=d.get("amount_usd"),
            amount_disclosed=d.get("amount_disclosed", True),
            currency=d.get("currency"),
            amount_native=d.get("amount_native"),
            source_url=d.get("source_url"),
            notes=d.get("notes", ""),
            confidence=d.get("confidence", InvestmentConfidence.MEDIUM.value),
            sources=d.get("sources", []),
            first_seen=d.get("first_seen"),
            last_updated=d.get("last_updated"),
        )
