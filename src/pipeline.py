"""
Pipeline Orchestrator (v2 — Normalized Schema)

Runs the full ingestion → dedup → classify → store cycle.
Uses a normalized five-entity data model:
  grantees.json       — entities that receive funding
  funders.json        — entities that give funding (auto-created from investor strings)
  grant_programs.json — durable program brands (usually manually seeded)
  grant_rounds.json   — specific cohorts (Gitcoin/Optimism auto-created; others manual)
  investments.json    — funding events join table (repurposed from project records)

CLI usage:
  python -m src.pipeline run               # fetch + dedup + classify (all sweep-1 sources)
  python -m src.pipeline run --sweep 2     # sweep-2 sector deep-dives
  python -m src.pipeline classify          # re-classify unclassified grantees
  python -m src.pipeline manual-import     # process templates/manual_import.csv
  python -m src.pipeline export            # regenerate all output exports
  python -m src.pipeline review list       # list review queue
  python -m src.pipeline review approve <id>
  python -m src.pipeline review reject <id>
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path
from typing import Optional

import yaml

from .models import (
    Project, RawCandidate, ReviewItem, ReviewStatus, DAccFlag,
    Grantee, Funder, GrantProgram, GrantProgramRound, Investment,
    InvestmentConfidence,
)
from .dedup import DedupEngine, _fuzzy_score
from .classifier import DAccClassifier, apply_classification_to_project
from .adapters.base import get_adapter, ADAPTER_REGISTRY

# Ensure all adapter modules are loaded (registers into ADAPTER_REGISTRY)
import importlib
for _mod in ["web_search"]:
    try:
        importlib.import_module(f".adapters.{_mod}", package="src")
    except Exception:
        pass

logger = logging.getLogger(__name__)

# Load .env from project root if present
_env_path = Path(__file__).parent.parent / ".env"
if _env_path.exists():
    with open(_env_path) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                os.environ.setdefault(_k.strip(), _v.strip())

CONFIG_DIR = Path(__file__).parent.parent / "config"
DATA_DIR = Path(__file__).parent.parent / "data"

GRANTEES_PATH = DATA_DIR / "grantees.json"
FUNDERS_PATH = DATA_DIR / "funders.json"
GRANT_PROGRAMS_PATH = DATA_DIR / "grant_programs.json"
GRANT_ROUNDS_PATH = DATA_DIR / "grant_rounds.json"
INVESTMENTS_PATH = DATA_DIR / "investments.json"   # repurposed as Investment join table
REVIEW_QUEUE_PATH = DATA_DIR / "review_queue.json"


# ── Data Store ─────────────────────────────────────────────────────────────────

@dataclass
class DataStore:
    """In-memory holder for all five normalized entities."""
    grantees: dict[str, Grantee] = field(default_factory=dict)
    funders: dict[str, Funder] = field(default_factory=dict)
    grant_programs: dict[str, GrantProgram] = field(default_factory=dict)
    grant_rounds: dict[str, GrantProgramRound] = field(default_factory=dict)
    investments: dict[str, Investment] = field(default_factory=dict)


# ── Storage helpers ─────────────────────────────────────────────────────────────

def _load_json_list(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        content = f.read().strip()
    if not content:
        return []
    data = json.loads(content)
    # Handle old export format wrapped in {"investments": [...]}
    if isinstance(data, dict) and "investments" in data:
        return data["investments"]
    return data if isinstance(data, list) else []


def _save_json_list(path: Path, records: list) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, default=str)


def load_store() -> DataStore:
    """Load all entity files into a DataStore."""
    store = DataStore()

    for d in _load_json_list(GRANTEES_PATH):
        g = Grantee.from_dict(d)
        store.grantees[g.id] = g

    for d in _load_json_list(FUNDERS_PATH):
        f = Funder.from_dict(d)
        store.funders[f.id] = f

    for d in _load_json_list(GRANT_PROGRAMS_PATH):
        gp = GrantProgram.from_dict(d)
        store.grant_programs[gp.id] = gp

    for d in _load_json_list(GRANT_ROUNDS_PATH):
        gr = GrantProgramRound.from_dict(d)
        store.grant_rounds[gr.id] = gr

    # Load investments.json — skip old-format Project records (they have "rounds", not "grantee_id")
    for d in _load_json_list(INVESTMENTS_PATH):
        if "grantee_id" not in d:
            continue  # old Project record format — ignored, start fresh
        inv = Investment.from_dict(d)
        store.investments[inv.id] = inv

    logger.info(
        f"Loaded store: {len(store.grantees)} grantees, {len(store.funders)} funders, "
        f"{len(store.grant_programs)} programs, {len(store.grant_rounds)} rounds, "
        f"{len(store.investments)} investments"
    )
    return store


def save_store(store: DataStore) -> None:
    """Persist all entity files from the DataStore."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _save_json_list(GRANTEES_PATH, [g.to_dict() for g in store.grantees.values()])
    _save_json_list(FUNDERS_PATH, [f.to_dict() for f in store.funders.values()])
    _save_json_list(GRANT_PROGRAMS_PATH, [gp.to_dict() for gp in store.grant_programs.values()])
    _save_json_list(GRANT_ROUNDS_PATH, [gr.to_dict() for gr in store.grant_rounds.values()])
    _save_json_list(INVESTMENTS_PATH, [inv.to_dict() for inv in store.investments.values()])
    logger.info(
        f"Saved: {len(store.grantees)} grantees, {len(store.funders)} funders, "
        f"{len(store.investments)} investments"
    )


def load_review_queue() -> list[ReviewItem]:
    if not REVIEW_QUEUE_PATH.exists():
        return []
    with open(REVIEW_QUEUE_PATH, encoding="utf-8") as f:
        raw = json.load(f)
    items = []
    for d in raw:
        cand = RawCandidate(**d["candidate"])
        candidate_project = None
        if d.get("candidate_project"):
            cp = d["candidate_project"]
            # Support both old Project format and new Grantee format
            candidate_project = Grantee.from_dict(cp)
        items.append(ReviewItem(
            id=d["id"],
            reason=d["reason"],
            candidate=cand,
            candidate_project=candidate_project,
            match_candidate_id=d.get("match_candidate_id"),
            match_score=d.get("match_score"),
            submitted_by=d.get("submitted_by"),
            submitted_at=d.get("submitted_at"),
            reviewed_by=d.get("reviewed_by"),
            reviewed_at=d.get("reviewed_at"),
            resolution=d.get("resolution"),
        ))
    return items


def save_review_queue(items: list[ReviewItem]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(REVIEW_QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump([item.to_dict() for item in items], f, indent=2, default=str)
    logger.info(f"Saved {len(items)} review items to {REVIEW_QUEUE_PATH}")


def _load_sources() -> dict:
    with open(CONFIG_DIR / "sources.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f).get("sources", {})


def _slug(name: str) -> str:
    """Generate a URL-safe slug from a name."""
    slug = name.lower()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug).strip("-")
    return slug[:64]


def _in_date_range(raw_date: Optional[str], start: Optional[str], end: Optional[str]) -> bool:
    """True if raw_date (YYYY-MM-DD prefix) is within [start, end], inclusive.
    Candidates with no date pass through when no range is specified."""
    if not start and not end:
        return True
    if not raw_date:
        return True  # unknown date — let through; dedup will handle duplicates
    d = raw_date[:10]
    if start and d < start:
        return False
    if end and d > end:
        return False
    return True


# ── Entity creation helpers ─────────────────────────────────────────────────────

def resolve_or_create_funder(
    raw_name: str,
    store: DataStore,
    review_queue: list[ReviewItem],
    near_miss_threshold: int = 75,
) -> str:
    """
    Look up raw_name against known Funders (by canonical name or alias).
    If not found, auto-create a minimal Funder record and return its id.

    If the new name fuzzy-scores >= near_miss_threshold against an existing
    funder, a ReviewItem (reason="funder_near_miss") is appended to review_queue
    so a human can decide whether to add an alias to the canonical funder record.
    The stub is still created so no investment data is lost.

    Funders created here can be enriched later via manual edits to funders.json.
    """
    raw_lower = raw_name.lower().strip()

    # 1. Exact match on canonical name or aliases
    for funder_id, funder in store.funders.items():
        if funder.name.lower() == raw_lower:
            return funder_id
        if any(a.lower() == raw_lower for a in funder.aliases):
            return funder_id

    # 2. Fuzzy near-miss check before creating a new stub
    best_score, best_id = 0.0, None
    for funder_id, funder in store.funders.items():
        score = _fuzzy_score(raw_name, funder.name)
        if score > best_score:
            best_score, best_id = score, funder_id

    # 3. Create the stub regardless — safe, preserves all investment data
    new_id = _slug(raw_name)
    if new_id in store.funders:
        new_id = new_id + "-" + str(uuid.uuid4())[:4]

    now = datetime.utcnow().isoformat() + "Z"
    store.funders[new_id] = Funder(
        id=new_id,
        name=raw_name,
        first_seen=date.today().isoformat(),
        last_updated=now,
    )
    logger.debug(f"Auto-created Funder: {raw_name!r} → {new_id}")

    # 4. Queue a review item if a near-miss was found
    if best_score >= near_miss_threshold and best_id:
        # Use a minimal RawCandidate carrying just the funder name so the review
        # list display ("candidate.raw_name") shows the ambiguous string.
        from .adapters.base import now_iso
        stub_candidate = RawCandidate(
            source_id="funder_dedup",
            source_url="",
            raw_name=raw_name,
            fetched_at=now_iso(),
        )
        review_queue.append(ReviewItem(
            id=str(uuid.uuid4()),
            reason="funder_near_miss",
            candidate=stub_candidate,
            candidate_project=None,
            match_candidate_id=best_id,
            match_score=best_score,
        ))
        logger.info(
            f"Funder near-miss: {raw_name!r} scored {best_score:.0f} against "
            f"existing funder {best_id!r} — stub {new_id!r} created, queued for review"
        )

    return new_id


def _candidate_to_new_grantee(candidate: RawCandidate, today: str, now: str) -> Grantee:
    """Create a new Grantee from a RawCandidate. Classification happens separately."""
    grantee_id = _slug(candidate.raw_name) + "-" + str(uuid.uuid4())[:8]
    return Grantee(
        id=grantee_id,
        name=candidate.raw_name,
        description=candidate.raw_description,
        website=candidate.raw_website,
        github=candidate.raw_github,
        ecosystem=candidate.raw_ecosystem,
        founders=candidate.raw_founders,
        open_source=candidate.raw_open_source,
        sources=[candidate.source_id],
        review_status=ReviewStatus.PENDING_REVIEW.value,
        first_seen=today,
        last_updated=now,
    )


def _candidate_to_investment(
    candidate: RawCandidate,
    grantee_id: str,
    lead_funder_id: Optional[str],
    co_funder_ids: list[str],
    today: str,
    now: str,
) -> Investment:
    """Create a normalized Investment record from a RawCandidate."""
    from .adapters.base import normalize_round_type, parse_amount_usd

    amount_usd = candidate.raw_amount_usd or parse_amount_usd(candidate.raw_amount)
    amount_disclosed = candidate.raw_amount_usd is not None or candidate.raw_amount is not None

    return Investment(
        id=str(uuid.uuid4()),
        grantee_id=grantee_id,
        lead_funder_id=lead_funder_id,
        co_funder_ids=co_funder_ids,
        investment_type=normalize_round_type(candidate.raw_round_type),
        date=candidate.raw_date,
        amount_usd=amount_usd,
        amount_disclosed=amount_disclosed,
        source_url=candidate.source_url,
        confidence=candidate.confidence,
        sources=[candidate.source_id],
        first_seen=today,
        last_updated=now,
    )


def _investment_is_duplicate(inv: Investment, store: DataStore) -> bool:
    """True if an equivalent Investment already exists in the store."""
    for existing in store.investments.values():
        if existing.grantee_id != inv.grantee_id:
            continue
        if existing.investment_type != inv.investment_type:
            continue
        if existing.lead_funder_id != inv.lead_funder_id:
            continue
        # Date proximity
        if existing.date and inv.date:
            try:
                from datetime import date as dt
                d1 = dt.fromisoformat(existing.date[:10])
                d2 = dt.fromisoformat(inv.date[:10])
                if abs((d1 - d2).days) > 30:
                    continue
            except (ValueError, TypeError):
                pass
        # Amount proximity
        if existing.amount_usd and inv.amount_usd:
            diff = abs(existing.amount_usd - inv.amount_usd) / max(existing.amount_usd, 1)
            if diff > 0.05:
                continue
        return True
    return False


# ── Pipeline steps ─────────────────────────────────────────────────────────────

def run_ingestion(
    sweep: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> list[RawCandidate]:
    """Fetch raw candidates from all configured sources for the given sweep.

    start_date / end_date (YYYY-MM-DD) are injected into each adapter's config so
    adapters can use them for native filtering.  A final post-fetch pass discards
    any candidates whose raw_date falls outside the requested range.
    """
    sources = _load_sources()
    all_candidates: list[RawCandidate] = []

    for source_id, source_cfg in sources.items():
        source_sweep = source_cfg.get("sweep")
        if sweep is not None and source_sweep != sweep:
            continue
        if source_sweep is None and sweep is not None:
            continue

        # Inject date range so adapters can use it for native or post-fetch filtering
        merged_cfg = dict(source_cfg)
        if start_date:
            merged_cfg["start_date"] = start_date
        if end_date:
            merged_cfg["end_date"] = end_date

        adapter_type = source_cfg.get("adapter_type", "manual")
        logger.info(f"Fetching from {source_id} ({adapter_type})...")
        try:
            adapter = get_adapter(source_id, merged_cfg)
            candidates = adapter.fetch()
            # Safety-net: discard candidates outside the requested date range
            if start_date or end_date:
                before = len(candidates)
                candidates = [c for c in candidates if _in_date_range(c.raw_date, start_date, end_date)]
                dropped = before - len(candidates)
                if dropped:
                    logger.info(f"  → dropped {dropped} candidates outside date range")
            logger.info(f"  → {len(candidates)} candidates from {source_id}")
            all_candidates.extend(candidates)
        except Exception as e:
            logger.warning(f"  ✗ {source_id} failed: {e}")

    return all_candidates


def run_dedup_and_merge(
    candidates: list[RawCandidate],
    store: DataStore,
    review_queue: list[ReviewItem],
) -> tuple[DataStore, list[ReviewItem]]:
    """
    Process candidates against existing grantees.
    - Funders are auto-created from raw investor strings.
    - Exact/auto_merge hits create new Investment records (deduped by type+funder+date+amount).
    - Fuzzy hits are sent to the review queue.
    - No matches create both a new Grantee and a new Investment.
    """
    engine = DedupEngine(list(store.grantees.values()))
    now = datetime.utcnow().isoformat() + "Z"
    today = date.today().isoformat()

    _rules = yaml.safe_load(open(CONFIG_DIR / "dedup_rules.yaml", encoding="utf-8"))
    funder_near_miss_threshold = _rules.get("funder_dedup", {}).get("near_miss_threshold", 75)

    new_count = merged_count = review_count = 0

    for candidate in candidates:
        # Resolve funders before dedup (creates Funder stubs if needed)
        lead_funder_id: Optional[str] = None
        co_funder_ids: list[str] = []
        if candidate.raw_investors:
            lead_funder_id = resolve_or_create_funder(
                candidate.raw_investors[0], store, review_queue, funder_near_miss_threshold
            )
            co_funder_ids = [
                resolve_or_create_funder(inv, store, review_queue, funder_near_miss_threshold)
                for inv in candidate.raw_investors[1:]
            ]

        result = engine.resolve(candidate)

        if result.outcome in ("exact_match", "auto_merge"):
            grantee = store.grantees[result.matched_project_id]
            grantee.last_updated = now
            if candidate.source_id not in grantee.sources:
                grantee.sources.append(candidate.source_id)
            inv = _candidate_to_investment(candidate, grantee.id, lead_funder_id, co_funder_ids, today, now)
            if not _investment_is_duplicate(inv, store):
                store.investments[inv.id] = inv
            merged_count += 1

        elif result.outcome == "fuzzy_match":
            review_count += 1
            if result.review_item:
                result.review_item.candidate_project = _candidate_to_new_grantee(candidate, today, now)
                review_queue.append(result.review_item)

        else:  # no_match
            new_grantee = _candidate_to_new_grantee(candidate, today, now)
            store.grantees[new_grantee.id] = new_grantee
            engine.add_to_index(new_grantee)
            inv = _candidate_to_investment(candidate, new_grantee.id, lead_funder_id, co_funder_ids, today, now)
            store.investments[inv.id] = inv
            new_count += 1

    logger.info(f"Dedup: {new_count} new, {merged_count} merged, {review_count} queued for review")
    return store, review_queue


def _has_recent_investment(grantee_id: str, store: DataStore) -> bool:
    """True if the grantee has an Investment with source_url dated 2025 or 2026."""
    for inv in store.investments.values():
        if (
            inv.grantee_id == grantee_id
            and inv.source_url
            and inv.date
            and inv.date[:4] in ("2025", "2026")
        ):
            return True
    return False


def run_classification(
    store: DataStore,
    force: bool = False,
    recent_only: bool = False,
) -> DataStore:
    """
    Classify unclassified grantees (or all if force=True).
    Requires ANTHROPIC_API_KEY environment variable.
    """
    classifier = DAccClassifier()
    to_classify = [
        g for g in store.grantees.values()
        if g.review_status != ReviewStatus.REJECTED.value
        and (force or g.dacc_flag == DAccFlag.UNCLASSIFIED.value)
        and (not recent_only or _has_recent_investment(g.id, store))
    ]
    logger.info(f"Classifying {len(to_classify)} grantees...")

    for i, grantee in enumerate(to_classify):
        try:
            result = classifier.classify(
                name=grantee.name,
                description=grantee.description,
            )
            apply_classification_to_project(grantee, result)  # works on Grantee (same fields)
            grantee.last_updated = datetime.utcnow().isoformat() + "Z"
            logger.info(
                f"  [{i+1}/{len(to_classify)}] {grantee.name} → "
                f"{grantee.dacc_flag} (score: {grantee.dacc_score})"
            )
        except Exception as e:
            logger.warning(f"  ✗ Classification failed for {grantee.name}: {e}")

    return store


# ── Review queue management ─────────────────────────────────────────────────────

def approve_review_item(item_id: str) -> None:
    """Move an approved review item's Grantee into the canonical store."""
    store = load_store()
    queue = load_review_queue()

    item = next((i for i in queue if i.id == item_id), None)
    if not item:
        print(f"Review item {item_id} not found.")
        return

    if item.candidate_project:
        grantee = item.candidate_project
        store.grantees[grantee.id] = grantee
        print(f"Added: {grantee.name}")

    item.resolution = "approved"
    item.reviewed_at = datetime.utcnow().isoformat() + "Z"

    save_store(store)
    save_review_queue(queue)


def reject_review_item(item_id: str) -> None:
    """Mark a review item as rejected."""
    queue = load_review_queue()
    item = next((i for i in queue if i.id == item_id), None)
    if not item:
        print(f"Review item {item_id} not found.")
        return
    item.resolution = "rejected"
    item.reviewed_at = datetime.utcnow().isoformat() + "Z"
    save_review_queue(queue)
    print(f"Rejected: {item.id}")


# ── CLI entry point ─────────────────────────────────────────────────────────────

def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="d/acc funding tracker pipeline")
    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser("run", help="Fetch + dedup + classify")
    run_parser.add_argument("--sweep", type=str, default=None)
    run_parser.add_argument("--no-classify", action="store_true")
    run_parser.add_argument(
        "--start-date", type=str, default=None, metavar="YYYY-MM-DD",
        help="Only include investments on or after this date",
    )
    run_parser.add_argument(
        "--end-date", type=str, default=None, metavar="YYYY-MM-DD",
        help="Only include investments on or before this date",
    )

    classify_parser = subparsers.add_parser("classify", help="Re-classify grantees")
    classify_parser.add_argument("--force", action="store_true", help="Re-classify all")
    classify_parser.add_argument(
        "--recent-only", action="store_true",
        help="Only classify grantees with a source URL and latest investment dated 2025 or 2026",
    )

    subparsers.add_parser("export", help="Regenerate all output exports")

    subparsers.add_parser("manual-import", help="Process manual_import.csv")

    review_parser = subparsers.add_parser("review", help="Manage review queue")
    review_sub = review_parser.add_subparsers(dest="review_cmd")
    review_sub.add_parser("list")
    approve_p = review_sub.add_parser("approve")
    approve_p.add_argument("id")
    reject_p = review_sub.add_parser("reject")
    reject_p.add_argument("id")

    args = parser.parse_args()

    if args.command == "run":
        store = load_store()
        queue = load_review_queue()
        candidates = run_ingestion(
            sweep=args.sweep,
            start_date=args.start_date,
            end_date=args.end_date,
        )
        store, queue = run_dedup_and_merge(candidates, store, queue)
        save_review_queue(queue)
        if not args.no_classify:
            store = run_classification(store)
        save_store(store)

    elif args.command == "classify":
        store = load_store()
        store = run_classification(store, force=args.force, recent_only=args.recent_only)
        save_store(store)

    elif args.command == "export":
        from .exporters import run_all_exports
        store = load_store()
        run_all_exports(store)

    elif args.command == "manual-import":
        from .adapters.base import ManualImportAdapter
        sources = _load_sources()
        manual_cfg = sources.get("manual_import", {"adapter_type": "manual"})
        adapter = ManualImportAdapter("manual_import", manual_cfg)
        candidates = adapter.fetch()
        logger.info(f"Manual import: {len(candidates)} candidates")
        store = load_store()
        queue = load_review_queue()
        store, queue = run_dedup_and_merge(candidates, store, queue)
        save_review_queue(queue)
        store = run_classification(store)
        save_store(store)

    elif args.command == "review":
        if args.review_cmd == "list":
            queue = load_review_queue()
            pending = [i for i in queue if not i.resolution]
            print(f"{len(pending)} pending review items:")
            for item in pending:
                if item.reason == "funder_near_miss":
                    name = f"funder: {item.candidate.raw_name!r}"
                else:
                    name = item.candidate_project.name if item.candidate_project else item.candidate.raw_name
                score_str = f"  match: {item.match_candidate_id} ({item.match_score:.0f}%)" if item.match_score else ""
                print(f"  {item.id[:8]}  {name}  [{item.reason}]{score_str}")
        elif args.review_cmd == "approve":
            approve_review_item(args.id)
        elif args.review_cmd == "reject":
            reject_review_item(args.id)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
