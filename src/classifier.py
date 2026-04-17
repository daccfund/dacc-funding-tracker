"""
d/acc Classification Engine

Classifies a project against the Four D's rubric using an LLM call.
The rubric, taxonomy, and examples are loaded from config at runtime —
no code changes needed when scoring criteria or sectors change.

Usage:
    classifier = DAccClassifier()
    result = classifier.classify(name="...", description="...")
    # result is a dict matching the LLM output schema in rubric.yaml
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

import yaml

CONFIG_DIR = Path(__file__).parent.parent / "config"


def _load_yaml(filename: str) -> dict:
    with open(CONFIG_DIR / filename, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _build_rubric_text(rubric: dict) -> str:
    """Render the rubric dimensions as structured text for the LLM prompt."""
    lines = []
    for dim_id, dim in rubric["dimensions"].items():
        lines.append(f"## {dim['label'].upper()}")
        lines.append(f"Question: {dim['question']}")
        lines.append(f"Description: {dim['description'].strip()}")
        lines.append("Scoring:")
        for score, desc in dim["scoring_guide"].items():
            lines.append(f"  {score}: {desc}")
        lines.append("Pass signals: " + "; ".join(dim.get("pass_signals", [])))
        lines.append("Fail signals: " + "; ".join(dim.get("fail_signals", [])))
        lines.append("")
    lines.append("## OVERALL SCORE THRESHOLDS")
    for flag, t in rubric["scoring"]["thresholds"].items():
        lines.append(f"  {flag}: {t}")
    return "\n".join(lines)


def _build_examples_text(examples: dict) -> str:
    """Render labeled examples as structured text for the LLM prompt."""
    lines = []
    for ex in examples.get("examples", []):
        lines.append(f"### {ex['name']}")
        lines.append(f"Description: {ex['description'].strip()}")
        lines.append(f"Quadrant: {ex.get('quadrant', 'N/A')}")
        lines.append(f"Sectors: {', '.join(ex.get('sectors', []))}")
        lines.append(f"Primitives: {', '.join(ex.get('primitives', []))}")
        lines.append("Four D's scores:")
        for dim, data in ex.get("four_ds", {}).items():
            lines.append(f"  {dim}: {data['score']} — {data['justification']}")
        lines.append(f"d/acc flag: {ex.get('dacc_flag', 'N/A')}")
        lines.append(f"Notes: {ex.get('notes', '').strip()}")
        lines.append("")
    return "\n".join(lines)


def _build_sector_context(taxonomy: dict, description: str) -> str:
    """Keyword-match description against sector keywords to provide pre-screening context."""
    desc_lower = description.lower()
    matched = []
    for sector_id, sector in taxonomy.get("sectors", {}).items():
        keywords = sector.get("keywords", [])
        if any(kw.lower() in desc_lower for kw in keywords):
            matched.append(f"{sector['label']} ({sector['quadrant']})")
    if matched:
        return "Potentially relevant sectors based on keywords: " + "; ".join(matched)
    return "No sectors matched via keyword pre-screening."


class DAccClassifier:
    """
    Classifies projects against the d/acc rubric using an LLM.

    Requires an Anthropic API key in the ANTHROPIC_API_KEY environment variable.
    The model, max_tokens, and temperature are configurable in rubric.yaml or
    overrideable at instantiation.
    """

    def __init__(
        self,
        model: str = "claude-opus-4-6",
        max_tokens: int = 2048,
    ):
        self.model = model
        self.max_tokens = max_tokens

        self.taxonomy = _load_yaml("taxonomy.yaml")
        self.rubric = _load_yaml("rubric.yaml")
        self.examples = _load_yaml("examples.yaml")

        self._rubric_text = _build_rubric_text(self.rubric)
        self._examples_text = _build_examples_text(self.examples)

    def _build_prompt(self, name: str, description: str) -> str:
        sector_context = _build_sector_context(self.taxonomy, description)
        template = self.rubric.get("llm_classification_prompt_template", "")
        # Use explicit replacement instead of str.format() to avoid conflicts
        # with JSON braces { } present in the template's schema example.
        prompt = template
        prompt = prompt.replace("{rubric_text}", self._rubric_text)
        prompt = prompt.replace("{examples_text}", self._examples_text)
        prompt = prompt.replace("{name}", name)
        prompt = prompt.replace("{description}", description)
        prompt = prompt.replace("{sector_context}", sector_context)
        return prompt

    def classify(
        self,
        name: str,
        description: str,
        extra_context: Optional[str] = None,
    ) -> dict:
        """
        Classify a project and return a dict with:
          four_ds, quadrant, sectors, primitives, classification_notes,
          dacc_flag, ambiguity_flags, dacc_score

        Raises RuntimeError if the Anthropic API call fails.
        """
        try:
            import anthropic
        except ImportError as e:
            raise ImportError("pip install anthropic") from e

        prompt = self._build_prompt(name, description)
        if extra_context:
            prompt += f"\n\nAdditional context: {extra_context}"

        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        message = client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )

        raw = message.content[0].text.strip()

        # Extract JSON from the response (handle markdown code blocks)
        if "```json" in raw:
            raw = raw.split("```json")[1].split("```")[0].strip()
        elif "```" in raw:
            raw = raw.split("```")[1].split("```")[0].strip()

        try:
            result = json.loads(raw)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"LLM returned non-JSON output: {raw[:200]}") from e

        # Compute dacc_score from four_ds
        four_ds = result.get("four_ds", {})
        total = sum(
            v.get("score", 0) if isinstance(v, dict) else v
            for v in four_ds.values()
        )
        result["dacc_score"] = total

        # Validate sectors and primitives against taxonomy
        valid_sectors = set(self.taxonomy.get("sectors", {}).keys())
        valid_primitives = set(self.taxonomy.get("primitives", {}).keys())
        result["sectors"] = [s for s in result.get("sectors", []) if s in valid_sectors]
        result["primitives"] = [p for p in result.get("primitives", []) if p in valid_primitives]

        return result

    def classify_batch(self, projects: list[dict]) -> list[dict]:
        """Classify a list of {name, description} dicts. Returns results in order."""
        return [self.classify(p["name"], p["description"]) for p in projects]


def apply_classification_to_project(project, classification: dict) -> None:
    """
    Mutates a Project object in place with classification results.
    Imported from models.py to avoid circular imports here.
    """
    from .models import FourDsScore, DAccFlag, ReviewStatus

    four_ds_data = classification.get("four_ds", {})
    project.four_ds = FourDsScore(
        defensive=four_ds_data.get("defensive", {}).get("score", 1) if isinstance(four_ds_data.get("defensive"), dict) else four_ds_data.get("defensive", 1),
        decentralized=four_ds_data.get("decentralized", {}).get("score", 1) if isinstance(four_ds_data.get("decentralized"), dict) else four_ds_data.get("decentralized", 1),
        democratic=four_ds_data.get("democratic", {}).get("score", 1) if isinstance(four_ds_data.get("democratic"), dict) else four_ds_data.get("democratic", 1),
        differential=four_ds_data.get("differential", {}).get("score", 1) if isinstance(four_ds_data.get("differential"), dict) else four_ds_data.get("differential", 1),
        defensive_justification=four_ds_data.get("defensive", {}).get("justification", "") if isinstance(four_ds_data.get("defensive"), dict) else "",
        decentralized_justification=four_ds_data.get("decentralized", {}).get("justification", "") if isinstance(four_ds_data.get("decentralized"), dict) else "",
        democratic_justification=four_ds_data.get("democratic", {}).get("justification", "") if isinstance(four_ds_data.get("democratic"), dict) else "",
        differential_justification=four_ds_data.get("differential", {}).get("justification", "") if isinstance(four_ds_data.get("differential"), dict) else "",
    )
    project.dacc_score = classification.get("dacc_score", project.four_ds.total)
    project.dacc_flag = classification.get("dacc_flag", DAccFlag.UNCLASSIFIED.value)
    project.quadrant = classification.get("quadrant", project.quadrant)
    project.sectors = classification.get("sectors", project.sectors)
    project.primitives = classification.get("primitives", project.primitives)
    project.classification_notes = classification.get("classification_notes", "")
    project.ambiguity_flags = classification.get("ambiguity_flags", [])
    project.review_status = ReviewStatus.AUTO_CLASSIFIED.value
