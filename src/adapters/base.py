"""
Base adapter class and shared utilities.

All source adapters inherit from BaseAdapter and implement fetch().
Config for each adapter comes from config/sources.yaml.

Adding a new source:
  1. Add an entry to config/sources.yaml
  2. Create a subclass here or in a new file in adapters/
  3. Register it in ADAPTER_REGISTRY at the bottom of this file
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

CONFIG_DIR = Path(__file__).parent.parent.parent / "config"


def _load_investment_types() -> dict:
    with open(CONFIG_DIR / "investment_types.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def normalize_round_type(raw: Optional[str]) -> str:
    """Map a raw round type string to a canonical investment_type ID."""
    if not raw:
        return "unknown"
    inv_types = _load_investment_types()
    mapping = inv_types.get("source_label_mapping", {})
    normalized = raw.lower().strip()
    return mapping.get(normalized, normalized)


def parse_amount_usd(raw: Optional[str]) -> Optional[float]:
    """Parse a raw amount string like '$2.5M', '500K', '1,200,000' into float USD."""
    if not raw:
        return None
    raw = str(raw).replace(",", "").replace("$", "").strip().upper()
    multiplier = 1.0
    if raw.endswith("B"):
        multiplier = 1_000_000_000
        raw = raw[:-1]
    elif raw.endswith("M"):
        multiplier = 1_000_000
        raw = raw[:-1]
    elif raw.endswith("K"):
        multiplier = 1_000
        raw = raw[:-1]
    try:
        return float(raw) * multiplier
    except ValueError:
        return None


def now_iso() -> str:
    return datetime.utcnow().isoformat() + "Z"


class BaseAdapter(ABC):
    """
    Abstract base for all source adapters.

    Subclasses implement fetch() and return a list of RawCandidate objects.
    The source_config is the entry from sources.yaml for this source.
    """

    def __init__(self, source_id: str, source_config: dict):
        self.source_id = source_id
        self.config = source_config

    @abstractmethod
    def fetch(self) -> list:
        """Fetch raw candidates from the source. Returns list[RawCandidate]."""
        ...

    def _make_candidate(self, **kwargs) -> "RawCandidate":
        """Convenience: import here to avoid circular imports in subclasses."""
        from ..models import RawCandidate
        return RawCandidate(
            source_id=self.source_id,
            fetched_at=now_iso(),
            **kwargs,
        )


class ManualImportAdapter(BaseAdapter):
    """
    Loads candidates from a CSV file.

    Expected CSV columns (all optional except name):
      name, description, website, github, amount_usd, date, investors,
      round_type, founders, ecosystem, open_source

    Usage:
      python -m src.pipeline manual-import --file path/to/import.csv
    """

    def fetch(self) -> list:
        import csv

        template_path = self.config.get("import_template", "templates/manual_import.csv")
        csv_path = Path(__file__).parent.parent.parent / template_path

        if not csv_path.exists():
            return []

        candidates = []
        with open(csv_path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if not row.get("name", "").strip():
                    continue
                investors_raw = row.get("investors", "")
                investors = [i.strip() for i in investors_raw.split(";") if i.strip()]
                founders_raw = row.get("founders", "")
                founders = [f.strip() for f in founders_raw.split(";") if f.strip()]
                ecosystem_raw = row.get("ecosystem", "")
                ecosystem = [e.strip() for e in ecosystem_raw.split(";") if e.strip()]

                candidates.append(self._make_candidate(
                    source_url=csv_path.as_posix(),
                    raw_name=row["name"].strip(),
                    raw_description=row.get("description", "").strip(),
                    raw_website=row.get("website") or None,
                    raw_github=row.get("github") or None,
                    raw_amount=row.get("amount") or None,
                    raw_amount_usd=parse_amount_usd(row.get("amount_usd")),
                    raw_date=row.get("date") or None,
                    raw_investors=investors,
                    raw_round_type=row.get("round_type") or None,
                    raw_founders=founders,
                    raw_ecosystem=ecosystem,
                    raw_open_source=row.get("open_source", "").lower() in ("true", "yes", "1"),
                    confidence="high",  # manually entered = high confidence
                ))
        return candidates



class ScraperAdapter(BaseAdapter):
    """
    Generic HTML scraper adapter using BeautifulSoup.
    Subclass and override _parse_html() for source-specific extraction.
    """

    def fetch(self) -> list:
        try:
            import requests
            from bs4 import BeautifulSoup
        except ImportError as e:
            raise ImportError("pip install requests beautifulsoup4") from e

        base_url = self.config.get("base_url", "")
        response = requests.get(base_url, timeout=30, headers={
            "User-Agent": "dacc-investment-tracker/1.0 (research; contact: hello@example.com)"
        })
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        return self._parse_html(soup)

    def _parse_html(self, soup) -> list:
        """Override in subclasses."""
        return []


# ── Adapter Registry ──────────────────────────────────────────────────────────
# Maps adapter_type string (from sources.yaml) to class.
# Add new adapter classes here.

ADAPTER_REGISTRY: dict[str, type[BaseAdapter]] = {
    "manual": ManualImportAdapter,
    "scraper": ScraperAdapter,
}


def get_adapter(source_id: str, source_config: dict) -> BaseAdapter:
    """Instantiate the correct adapter for a given source config entry."""
    adapter_type = source_config.get("adapter_type", "manual")
    cls = ADAPTER_REGISTRY.get(adapter_type)
    if cls is None:
        raise ValueError(f"Unknown adapter_type '{adapter_type}' for source '{source_id}'")
    return cls(source_id, source_config)
