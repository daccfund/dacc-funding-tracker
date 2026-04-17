"""
Web Search Adapter

Sweeps the web for d/acc investments using configurable search queries
and multiple backends (Exa, Tavily, Brave).

Three sweep modes (all config-driven in config/web_search.yaml):
  Sweep 1: Sector keyword queries — one set of queries per sector in taxonomy.yaml
  Sweep 2: Find-similar — use Exa to find pages similar to known strong d/acc projects
  Sweep 3: Investor portfolio queries — search known d/acc-aligned investor portfolios

Each search result is passed through an LLM extraction step (claude-haiku)
to pull structured metadata (name, description, round_type, amount, etc.)
before being emitted as a RawCandidate.

Usage via pipeline CLI:
  python -m src.pipeline run --sweep 1   # sector keyword sweep
  python -m src.pipeline run --sweep 2   # find-similar sweep (Exa only)
  python -m src.pipeline run --sweep 3   # investor portfolio sweep

Or directly:
  from src.adapters.web_search import WebSearchAdapter
  adapter = WebSearchAdapter("web_search_sweep1", config)
  candidates = adapter.fetch()
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import yaml

from .base import BaseAdapter, ADAPTER_REGISTRY, now_iso

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).parent.parent.parent / "config"
DATA_DIR = Path(__file__).parent.parent.parent / "data"


def _load_web_search_config() -> dict:
    with open(CONFIG_DIR / "web_search.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _load_taxonomy() -> dict:
    with open(CONFIG_DIR / "taxonomy.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


# ── Cache ─────────────────────────────────────────────────────────────────────

class URLCache:
    """
    Simple URL-keyed cache persisted as JSON.
    Stores {url: {fetched_at: ISO, results: [...]}} to avoid re-fetching.
    """

    def __init__(self, path: Path, ttl_days: int = 7):
        self.path = path
        self.ttl = timedelta(days=ttl_days)
        self._data: dict = {}
        if path.exists():
            try:
                with open(path, encoding="utf-8") as f:
                    self._data = json.load(f)
            except Exception:
                self._data = {}

    def get(self, key: str) -> Optional[list]:
        entry = self._data.get(key)
        if not entry:
            return None
        try:
            fetched_at = datetime.fromisoformat(entry["fetched_at"].replace("Z", "+00:00"))
            if datetime.now().astimezone() - fetched_at > self.ttl:
                return None
        except Exception:
            return None
        return entry.get("results")

    def set(self, key: str, results: list) -> None:
        self._data[key] = {"fetched_at": now_iso(), "results": results}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2)


# ── Search backends ───────────────────────────────────────────────────────────

class SearchResult:
    """Unified search result across backends."""
    def __init__(self, url: str, title: str, snippet: str, score: float = 0.5):
        self.url = url
        self.title = title
        self.snippet = snippet
        self.score = score


def _search_exa(query: str, cfg: dict) -> list[SearchResult]:
    """Neural semantic search via Exa."""
    try:
        from exa_py import Exa
    except ImportError as e:
        raise ImportError("pip install exa-py") from e

    api_key = os.environ.get("EXA_API_KEY", "")
    if not api_key:
        raise ValueError("EXA_API_KEY environment variable not set")

    exa = Exa(api_key=api_key)
    exa_cfg = cfg.get("exa", {})

    kwargs = {
        "num_results": exa_cfg.get("num_results", 10),
        "type": exa_cfg.get("model", "neural"),
    }
    if exa_cfg.get("include_text"):
        kwargs["text"] = True

    response = exa.search(query, **kwargs)
    results = []
    for r in response.results:
        snippet = getattr(r, "text", "") or getattr(r, "highlights", [""])[0] if hasattr(r, "highlights") else ""
        if isinstance(snippet, list):
            snippet = " ".join(snippet)
        results.append(SearchResult(
            url=r.url,
            title=r.title or "",
            snippet=snippet[:600] if snippet else "",
            score=getattr(r, "score", 0.5) or 0.5,
        ))
    return results


def _find_similar_exa(seed_url: str, cfg: dict) -> list[SearchResult]:
    """Find pages similar to a known URL (Exa only)."""
    try:
        from exa_py import Exa
    except ImportError as e:
        raise ImportError("pip install exa-py") from e

    api_key = os.environ.get("EXA_API_KEY", "")
    if not api_key:
        raise ValueError("EXA_API_KEY environment variable not set")

    exa = Exa(api_key=api_key)
    sweep2_cfg = cfg.get("sweep_2", {})
    num_results = sweep2_cfg.get("num_results", 8)

    response = exa.find_similar(seed_url, num_results=num_results)
    results = []
    for r in response.results:
        snippet = getattr(r, "text", "") or ""
        results.append(SearchResult(
            url=r.url,
            title=r.title or "",
            snippet=snippet[:600],
            score=getattr(r, "score", 0.5) or 0.5,
        ))
    return results


def _search_tavily(query: str, cfg: dict) -> list[SearchResult]:
    """AI-summarized search via Tavily."""
    try:
        from tavily import TavilyClient
    except ImportError as e:
        raise ImportError("pip install tavily-python") from e

    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        raise ValueError("TAVILY_API_KEY environment variable not set")

    tavily_cfg = cfg.get("tavily", {})
    client = TavilyClient(api_key=api_key)
    response = client.search(
        query,
        search_depth=tavily_cfg.get("search_depth", "advanced"),
        max_results=tavily_cfg.get("max_results", 10),
        include_answer=tavily_cfg.get("include_answer", False),
    )
    results = []
    for r in response.get("results", []):
        results.append(SearchResult(
            url=r.get("url", ""),
            title=r.get("title", ""),
            snippet=r.get("content", "")[:600],
            score=r.get("score", 0.5),
        ))
    return results


def _search_brave(query: str, cfg: dict) -> list[SearchResult]:
    """Standard web search via Brave Search API."""
    try:
        import requests
    except ImportError as e:
        raise ImportError("pip install requests") from e

    api_key = os.environ.get("BRAVE_API_KEY", "")
    if not api_key:
        raise ValueError("BRAVE_API_KEY environment variable not set")

    brave_cfg = cfg.get("brave", {})
    response = requests.get(
        "https://api.search.brave.com/res/v1/web/search",
        headers={"Api-Key": api_key, "Accept": "application/json"},
        params={"q": query, "count": brave_cfg.get("count", 10)},
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    results = []
    for r in data.get("web", {}).get("results", []):
        results.append(SearchResult(
            url=r.get("url", ""),
            title=r.get("title", ""),
            snippet=r.get("description", "")[:600],
            score=0.5,
        ))
    return results


def _call_search_backend(query: str, cfg: dict) -> list[SearchResult]:
    """Try primary backend; fall back to secondary if it fails."""
    backend_cfg = cfg.get("backend", {})
    primary = backend_cfg.get("primary", "exa")
    fallback = backend_cfg.get("fallback", "tavily")

    backends = {"exa": _search_exa, "tavily": _search_tavily, "brave": _search_brave}

    for backend_name in [primary, fallback]:
        fn = backends.get(backend_name)
        if fn is None:
            continue
        try:
            return fn(query, backend_cfg)
        except Exception as e:
            logger.warning(f"Backend '{backend_name}' failed for query '{query[:60]}...': {e}")

    return []


# ── LLM metadata extraction ───────────────────────────────────────────────────

def _extract_metadata(result: SearchResult, cfg: dict) -> Optional[dict]:
    """
    Use an LLM (claude-haiku) to extract structured investment metadata
    from a search result title + snippet.
    Returns a dict or None if the result is not a valid investment record.
    """
    try:
        import anthropic
    except ImportError as e:
        raise ImportError("pip install anthropic") from e

    extraction_cfg = cfg.get("extraction", {})
    prompt_template = cfg.get("extraction_prompt", "")
    model = extraction_cfg.get("model", "claude-haiku-4-5-20251001")
    max_tokens = extraction_cfg.get("max_tokens", 512)
    min_confidence = extraction_cfg.get("min_confidence", 0.4)

    prompt = prompt_template.format(
        title=result.title,
        url=result.url,
        snippet=result.snippet or "(no snippet available)",
    )

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    message = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )

    raw = message.content[0].text.strip()
    if "```" in raw:
        raw = raw.split("```")[1].split("```")[0].strip()
        if raw.startswith("json"):
            raw = raw[4:].strip()

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.debug(f"LLM extraction returned non-JSON for {result.url}: {raw[:100]}")
        return None

    # Filter out non-investment records and low confidence
    if not data.get("is_investment_record"):
        return None
    confidence = float(data.get("confidence", 0))
    if confidence < min_confidence:
        return None

    return data


# ── Query generation ──────────────────────────────────────────────────────────

def _build_year_str(start_date: Optional[str], end_date: Optional[str]) -> str:
    """Return a year string for use in search query templates.

    Examples:
      start=2024-01-01, end=2025-12-31 → "2024 OR 2025"
      start=2025-06-01, end=None       → "2025 OR 2026"  (to current year)
      start=None,       end=2025-12-31 → "2025"
      start=None,       end=None       → str(current_year)
    """
    current_year = datetime.now().year
    if not start_date and not end_date:
        return str(current_year)

    start_year = int(start_date[:4]) if start_date else current_year
    end_year = int(end_date[:4]) if end_date else current_year

    years = list(range(start_year, end_year + 1))
    return " OR ".join(str(y) for y in years)


def _generate_sweep1_queries(
    cfg: dict,
    taxonomy: dict,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> list[tuple[str, str]]:
    """
    Returns list of (query, sector_id) tuples for sweep 1.
    Uses per-sector overrides if present, otherwise applies generic templates.
    """
    templates = cfg.get("sweep_1_templates", [])
    sector_overrides = cfg.get("sector_overrides", {})
    sectors = taxonomy.get("sectors", {})
    primitives = taxonomy.get("primitives", {})
    year_str = _build_year_str(start_date, end_date)

    queries = []
    for sector_id, sector in sectors.items():
        override = sector_overrides.get(sector_id)
        if override:
            for q in override.get("queries", []):
                queries.append((q, sector_id))
        else:
            # Build template variables
            keywords = sector.get("keywords", [])[:3]
            keyword_str = " OR ".join(f'"{kw}"' for kw in keywords) if keywords else sector["label"]

            # Primitives for this sector
            related_prims = [
                p["label"] for p in primitives.values()
                if sector_id in p.get("related_sectors", [])
            ]
            prim_str = " OR ".join(related_prims[:3]) if related_prims else ""

            for template in templates:
                q = template.format(
                    sector_label=sector["label"],
                    sector_keywords=keyword_str,
                    quadrant_label=sector.get("quadrant", ""),
                    primitives=prim_str,
                    year=year_str,
                )
                queries.append((q, sector_id))

    return queries


def _generate_sweep2_seeds(cfg: dict, existing_investments_path: Path) -> list[str]:
    """
    Returns URL seeds for Exa find_similar.
    Uses static seeds from config + website URLs of strong/partial d/acc projects.
    """
    sweep2_cfg = cfg.get("sweep_2", {})
    seeds = list(sweep2_cfg.get("static_seeds", []))

    if existing_investments_path.exists():
        try:
            with open(existing_investments_path, encoding="utf-8") as f:
                investments = json.load(f)
            for inv in investments:
                if inv.get("dacc_flag") in ("strong", "partial") and inv.get("website"):
                    seeds.append(inv["website"])
        except Exception:
            pass

    # Deduplicate preserving order
    seen = set()
    unique_seeds = []
    for s in seeds:
        if s not in seen:
            seen.add(s)
            unique_seeds.append(s)

    return unique_seeds


def _generate_sweep3_queries(cfg: dict) -> list[tuple[str, str]]:
    """Returns (query, 'sweep3') tuples for investor portfolio sweep."""
    queries = cfg.get("sweep_3", {}).get("investor_queries", [])
    return [(q, "sweep3") for q in queries]


# ── Main adapter ──────────────────────────────────────────────────────────────

class WebSearchAdapter(BaseAdapter):
    """
    Multi-sweep web search adapter.

    source_config must include a 'sweep' field (1, 2, or 3) to indicate
    which sweep mode to run. The pipeline assigns the correct sweep via
    sources.yaml entries.
    """

    # Map sources.yaml sweep names to internal modes
    SWEEP_MODES = {
        "web_keywords": "keywords",
        "web_similar":  "similar",
        "web_investors": "investors",
        # Legacy numeric aliases kept for backwards compatibility
        1: "keywords",
        2: "similar",
        3: "investors",
    }

    def fetch(self) -> list:
        cfg = _load_web_search_config()
        taxonomy = _load_taxonomy()
        sweep_raw = self.config.get("sweep", "web_keywords")
        mode = self.SWEEP_MODES.get(sweep_raw)
        if mode is None:
            logger.warning(f"Unknown web search sweep '{sweep_raw}'. Skipping.")
            return []

        start_date: Optional[str] = self.config.get("start_date")
        end_date: Optional[str] = self.config.get("end_date")

        # Set up cache
        cache_cfg = cfg.get("cache", {})
        cache_enabled = cache_cfg.get("enabled", True)
        cache_path = DATA_DIR / cache_cfg.get("path", "raw_cache/web_search_cache.json").replace("data/", "")
        cache = URLCache(cache_path, ttl_days=cache_cfg.get("ttl_days", 7))

        rate_cfg = cfg.get("rate_limit", {})
        delay = rate_cfg.get("delay_between_queries_sec", 1.5)
        max_queries = rate_cfg.get("max_queries_per_run", 60)

        if mode == "keywords":
            query_pairs = _generate_sweep1_queries(cfg, taxonomy, start_date, end_date)
        elif mode == "similar":
            if not cfg.get("sweep_2", {}).get("enabled", True):
                logger.info("web_similar sweep is disabled in config/web_search.yaml. Skipping.")
                return []
            exa_available = bool(os.environ.get("EXA_API_KEY"))
            if not exa_available:
                logger.warning("web_similar sweep requires EXA_API_KEY. Skipping.")
                return []
            seeds = _generate_sweep2_seeds(cfg, DATA_DIR / "investments.json")
            query_pairs = [("__find_similar__:" + seed, "web_similar") for seed in seeds]
        elif mode == "investors":
            query_pairs = _generate_sweep3_queries(cfg)
        else:
            logger.warning(f"Unhandled mode '{mode}'")
            return []

        # Apply query cap
        query_pairs = query_pairs[:max_queries]
        logger.info(f"WebSearchAdapter {sweep_raw}: {len(query_pairs)} queries")

        all_candidates = []
        seen_urls: set[str] = set()

        for i, (query, sector_hint) in enumerate(query_pairs):
            logger.info(f"  [{i+1}/{len(query_pairs)}] {query[:80]}")

            # Fetch search results (cached or live)
            cache_key = f"search:{query}"
            raw_results = cache.get(cache_key) if cache_enabled else None

            if raw_results is None:
                try:
                    if query.startswith("__find_similar__:"):
                        seed_url = query[len("__find_similar__:"):]
                        results = _find_similar_exa(seed_url, cfg.get("backend", {}))
                    else:
                        results = _call_search_backend(query, cfg)
                    raw_results = [
                        {"url": r.url, "title": r.title, "snippet": r.snippet, "score": r.score}
                        for r in results
                    ]
                    if cache_enabled:
                        cache.set(cache_key, raw_results)
                    time.sleep(delay)
                except Exception as e:
                    logger.warning(f"  Search failed: {e}")
                    continue
            else:
                logger.debug(f"  (cache hit)")

            # Process each result
            for raw in raw_results:
                url = raw.get("url", "")
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)

                result = SearchResult(
                    url=url,
                    title=raw.get("title", ""),
                    snippet=raw.get("snippet", ""),
                    score=raw.get("score", 0.5),
                )

                # LLM extraction
                try:
                    metadata = _extract_metadata(result, cfg)
                except Exception as e:
                    logger.debug(f"  Extraction error for {url}: {e}")
                    continue

                if metadata is None:
                    continue

                # Determine confidence level
                conf_score = float(metadata.get("confidence", 0.5))
                if conf_score >= 0.7:
                    confidence = "high"
                elif conf_score >= 0.4:
                    confidence = "medium"
                else:
                    continue  # below min threshold

                raw_date = metadata.get("date")
                if raw_date:
                    raw_date = raw_date[:10]  # normalise to YYYY-MM-DD

                # Post-extraction date filter
                if start_date and raw_date and raw_date < start_date:
                    continue
                if end_date and raw_date and raw_date > end_date:
                    continue

                candidate = self._make_candidate(
                    source_url=url,
                    raw_name=metadata.get("name") or result.title or url,
                    raw_description=metadata.get("description") or result.snippet or "",
                    raw_website=metadata.get("website") or url,
                    raw_github=metadata.get("github"),
                    raw_amount=None,
                    raw_amount_usd=metadata.get("amount_usd"),
                    raw_date=raw_date,
                    raw_investors=metadata.get("investors") or [],
                    raw_round_type=metadata.get("round_type"),
                    raw_founders=metadata.get("founders") or [],
                    raw_ecosystem=metadata.get("ecosystem") or [],
                    raw_open_source=metadata.get("open_source"),
                    confidence=confidence,
                )
                all_candidates.append(candidate)

        logger.info(f"WebSearchAdapter {sweep_raw}: {len(all_candidates)} candidates extracted")
        return all_candidates


# Register all three sweep variants
ADAPTER_REGISTRY["web_search"] = WebSearchAdapter
