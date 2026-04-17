"""
Exporters

Generates output files for each consumer defined in config/output_schemas.yaml.
Add a new consumer in the config file — no code changes required.

Accepts a DataStore from pipeline.py and denormalizes grantees + investments
before applying filters, sorting, and field selection.

Usage:
  from src.exporters import run_all_exports
  run_all_exports(store)
"""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from .pipeline import DataStore

CONFIG_DIR = Path(__file__).parent.parent / "config"
DATA_DIR = Path(__file__).parent.parent / "data"

logger = logging.getLogger(__name__)


def _load_schemas() -> dict:
    with open(CONFIG_DIR / "output_schemas.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f).get("consumers", {})


def _load_taxonomy() -> dict:
    with open(CONFIG_DIR / "taxonomy.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _load_rubric() -> dict:
    with open(CONFIG_DIR / "rubric.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _get_nested(obj: dict, path: str, default=None):
    """Traverse a dot-separated path in a nested dict."""
    parts = path.split(".")
    current = obj
    for p in parts:
        if not isinstance(current, dict):
            return default
        current = current.get(p, default)
        if current is default:
            return default
    return current


def _apply_filter(records: list[dict], filter_cfg: Optional[dict]) -> list[dict]:
    if not filter_cfg:
        return records
    result = []
    for p in records:
        match = True
        for key, values in filter_cfg.items():
            if not isinstance(values, list):
                continue
            if key.endswith("_exclude"):
                field = key[: -len("_exclude")]
                val = _get_nested(p, field)
                if val in values:
                    match = False
                    break
            else:
                val = _get_nested(p, key)
                if val not in values:
                    match = False
                    break
        if match:
            result.append(p)
    return result


def _apply_sort(records: list[dict], sort_by, sort_order: str) -> list[dict]:
    if not sort_by:
        return records
    fields = sort_by if isinstance(sort_by, list) else [sort_by]
    reverse = sort_order == "desc"
    for field in reversed(fields):
        records = sorted(
            records,
            key=lambda p: (
                _get_nested(p, field) or 0
                if isinstance(_get_nested(p, field), (int, float))
                else str(_get_nested(p, field) or "")
            ),
            reverse=reverse,
        )
    return records


def _denormalize_grantee(grantee_dict: dict, investments: list[dict], funders: dict) -> dict:
    """
    Join a grantee record with its investments and resolve funder names.
    Adds: total_raised_usd, rounds (backward-compat), latest_* fields.
    """
    # Sort investments: dated ones first (most recent first), then undated
    dated = sorted(
        [i for i in investments if i.get("date")],
        key=lambda i: i["date"],
        reverse=True,
    )
    undated = [i for i in investments if not i.get("date")]
    sorted_invs = dated + undated

    # Total raised from disclosed investments
    disclosed = [i["amount_usd"] for i in investments if i.get("amount_disclosed") and i.get("amount_usd")]
    grantee_dict["total_raised_usd"] = sum(disclosed) if disclosed else None

    # Latest investment metadata
    latest = sorted_invs[0] if sorted_invs else None
    if latest:
        lead_funder_id = latest.get("lead_funder_id")
        funder_rec = funders.get(lead_funder_id) if lead_funder_id else None
        grantee_dict["latest_round_type"] = latest.get("investment_type")
        grantee_dict["latest_round_date"] = latest.get("date")
        grantee_dict["latest_round_source"] = latest.get("source_url")
        grantee_dict["lead_funder"] = funder_rec["name"] if funder_rec else lead_funder_id

    # Backward-compat "rounds" key — downstream consumers that use rounds[] still work
    def _funder_name(fid):
        if not fid:
            return None
        rec = funders.get(fid)
        return rec["name"] if rec else fid

    grantee_dict["rounds"] = [
        {
            "round_type": i.get("investment_type"),
            "date": i.get("date"),
            "amount_usd": i.get("amount_usd"),
            "amount_disclosed": i.get("amount_disclosed"),
            "lead_investors": [_funder_name(i.get("lead_funder_id"))] if i.get("lead_funder_id") else [],
            "co_investors": [_funder_name(fid) for fid in (i.get("co_funder_ids") or [])],
            "lead_funder_id": i.get("lead_funder_id"),
            "co_funder_ids": i.get("co_funder_ids"),
            "grant_round_id": i.get("grant_round_id"),
            "source_url": i.get("source_url"),
            "notes": i.get("notes"),
        }
        for i in sorted_invs
    ]

    return grantee_dict


def _build_denormalized_records(store: "DataStore") -> list[dict]:
    """
    Produce a flat list of dicts, one per grantee, with investments joined in.
    This is the input to all export functions.
    """
    # Index investments by grantee_id
    inv_by_grantee: dict[str, list[dict]] = {}
    for inv in store.investments.values():
        inv_by_grantee.setdefault(inv.grantee_id, []).append(inv.to_dict())

    # Index funders by id
    funders = {fid: f.to_dict() for fid, f in store.funders.items()}

    records = []
    for grantee in store.grantees.values():
        grantee_dict = grantee.to_dict()
        grantee_investments = inv_by_grantee.get(grantee.id, [])
        record = _denormalize_grantee(grantee_dict, grantee_investments, funders)
        records.append(record)

    return records


def _grantee_to_flat_dict(record: dict) -> dict:
    """Flatten a denormalized grantee dict for CSV export."""
    flat = {}
    for k, v in record.items():
        if k == "rounds":
            continue
        if k == "four_ds" and isinstance(v, dict):
            for dim in ["defensive", "decentralized", "democratic", "differential"]:
                flat[f"four_ds.{dim}"] = v.get(dim, "")
        elif isinstance(v, list):
            flat[k] = "; ".join(str(i) for i in v)
        else:
            flat[k] = v

    # Promote latest round fields (using backward-compat rounds key)
    rounds = record.get("rounds", [])
    if rounds:
        latest = rounds[0]  # already sorted most-recent-first by _denormalize_grantee
        flat["latest_round_type"] = latest.get("round_type", "")
        flat["latest_round_date"] = latest.get("date", "")
        flat["latest_round_amount_usd"] = latest.get("amount_usd", "")
        flat["lead_investors"] = "; ".join(
            n for n in latest.get("lead_investors", []) if n
        )

    flat["total_raised_usd"] = record.get("total_raised_usd", "")
    return flat


def _select_fields(record: dict, include_fields, exclude_fields: list) -> dict:
    """Select/exclude fields from a record."""
    if include_fields == "all":
        result = dict(record)
    elif isinstance(include_fields, list):
        result = {}
        for field_spec in include_fields:
            if isinstance(field_spec, str):
                if field_spec in record:
                    result[field_spec] = record[field_spec]
            elif isinstance(field_spec, dict):
                for key, sub_spec in field_spec.items():
                    if key in record:
                        if isinstance(record[key], list) and isinstance(sub_spec, dict):
                            sub_fields = sub_spec.get("include", [])
                            result[key] = [
                                {f: item.get(f) for f in sub_fields}
                                for item in record[key]
                            ]
                        else:
                            result[key] = record[key]
    else:
        result = dict(record)

    for field in (exclude_fields or []):
        result.pop(field, None)

    return result


def export_json(
    records: list[dict],
    consumer_id: str,
    schema: dict,
    taxonomy: Optional[dict] = None,
    rubric: Optional[dict] = None,
) -> None:
    filter_cfg = schema.get("filter") if schema.get("filter") != "none" else None
    records = _apply_filter(records, filter_cfg)
    records = _apply_sort(records, schema.get("sort_by"), schema.get("sort_order", "desc"))

    include = schema.get("include_fields", "all")
    exclude = schema.get("exclude_fields", [])
    records = [_select_fields(r, include, exclude) for r in records]

    output = {"investments": records, "count": len(records)}

    extra = schema.get("extra", {})
    if extra.get("include_taxonomy") and taxonomy:
        output["taxonomy"] = taxonomy
    if extra.get("include_rubric") and rubric:
        output["rubric"] = rubric

    output_path = DATA_DIR / schema["output_path"].replace("data/", "", 1)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, default=str)

    logger.info(f"[{consumer_id}] Exported {len(records)} records → {output_path}")


def export_csv(records: list[dict], consumer_id: str, schema: dict) -> None:
    filter_cfg = schema.get("filter") if schema.get("filter") != "none" else None
    records = _apply_filter(records, filter_cfg)
    records = _apply_sort(records, schema.get("sort_by"), schema.get("sort_order", "desc"))

    flat_records = [_grantee_to_flat_dict(r) for r in records]

    include = schema.get("include_fields", "all")
    if include == "all":
        columns = list(flat_records[0].keys()) if flat_records else []
    else:
        columns = [f for f in include if isinstance(f, str)]

    output_path = DATA_DIR / schema["output_path"].replace("data/", "", 1)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(flat_records)

    logger.info(f"[{consumer_id}] Exported {len(flat_records)} rows → {output_path}")


def run_all_exports(store: "DataStore") -> None:
    """Run all configured exports from output_schemas.yaml."""
    schemas = _load_schemas()
    taxonomy = _load_taxonomy()
    rubric = _load_rubric()

    # Build denormalized records once; reused by all consumers
    records = _build_denormalized_records(store)
    logger.info(f"Exporting {len(records)} grantees across {len(schemas)} consumers...")

    for consumer_id, schema in schemas.items():
        fmt = schema.get("format", "json")
        try:
            if fmt == "json":
                export_json(records, consumer_id, schema, taxonomy, rubric)
            elif fmt == "csv":
                export_csv(records, consumer_id, schema)
            else:
                logger.warning(f"Unknown format '{fmt}' for consumer '{consumer_id}'")
        except Exception as e:
            logger.error(f"Export failed for '{consumer_id}': {e}")
