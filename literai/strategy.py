from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SearchStrategy:
    name: str
    question: str | None
    data: dict[str, Any]

    @classmethod
    def load(cls, path: str | Path) -> "SearchStrategy":
        text = Path(path).read_text(encoding="utf-8")
        try:
            import yaml
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "PyYAML is required for strategy files. Install dependencies with: pip install -r requirements.txt"
            ) from exc
        data = yaml.safe_load(text)
        return cls(name=data["name"], question=data.get("question"), data=data)


@dataclass(frozen=True)
class TranslatedQuery:
    query: str
    source: str
    mode: str


class StrategyTranslator:
    def translate(self, strategy: SearchStrategy, source: str, mode: str) -> TranslatedQuery:
        source_queries = strategy.data.get("source_queries", {})
        source_config = source_queries.get(source)
        if not source_config:
            available = ", ".join(sorted(source_queries)) or "none"
            raise ValueError(f"Strategy has no query for source '{source}'. Available: {available}")
        modes = source_config.get("modes", {})
        query = modes.get(mode)
        if not query:
            available = ", ".join(sorted(modes)) or "none"
            raise ValueError(f"Strategy has no mode '{mode}' for source '{source}'. Available: {available}")
        return TranslatedQuery(query=query, source=source, mode=mode)


def classify_papers(strategy: SearchStrategy, papers: list) -> dict[str, tuple[str, list[str]]]:
    rules = strategy.data.get("match_rules", {})
    return {paper.source_id: classify_paper(rules, paper) for paper in papers}


def classify_paper(rules: dict[str, Any], paper: Any) -> tuple[str, list[str]]:
    text_by_field = {
        "title": paper.title or "",
        "abstract": paper.abstract or "",
        "journal": paper.journal or "",
    }
    full_text = " ".join(text_by_field.values())
    reasons: list[str] = []

    exact_phrases = rules.get("exact_phrases", [])
    for phrase in exact_phrases:
        field = _field_contains(text_by_field, phrase)
        if field:
            reasons.append(f"{field} contains exact phrase: {phrase}")
            reasons.extend(_domain_reasons(rules, text_by_field))
            return "exact_phrase", reasons

    synonym_phrases = rules.get("synonym_phrases", [])
    for phrase in synonym_phrases:
        field = _field_contains(text_by_field, phrase)
        if field:
            reasons.append(f"{field} contains synonym phrase: {phrase}")
            reasons.extend(_domain_reasons(rules, text_by_field))
            return "synonym_match", reasons

    for group in rules.get("strong_term_groups", []):
        missing = [term for term in group if not _contains(full_text, term)]
        if not missing:
            reasons.append("title/abstract/journal contain all terms: " + ", ".join(group))
            reasons.extend(_domain_reasons(rules, text_by_field))
            return "strong_terms", reasons

    domain_reasons = _domain_reasons(rules, text_by_field)
    if domain_reasons:
        return "domain_match", domain_reasons

    return "weak_match", ["No configured high-confidence rule matched title, abstract, or journal"]


def _domain_reasons(rules: dict[str, Any], text_by_field: dict[str, str]) -> list[str]:
    reasons = []
    for term in rules.get("domain_terms", []):
        field = _field_contains(text_by_field, term)
        if field:
            reasons.append(f"{field} contains domain term: {term}")
    return reasons


def _field_contains(text_by_field: dict[str, str], term: str) -> str | None:
    for field, text in text_by_field.items():
        if _contains(text, term):
            return field
    return None


def _contains(text: str, term: str) -> bool:
    pattern = r"(?<!\w)" + re.escape(term).replace(r"\ ", r"\s+") + r"(?!\w)"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def decode_match_reasons(value: str | None) -> list[str]:
    if not value:
        return []
    return json.loads(value)
