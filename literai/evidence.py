from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any


EVIDENCE_FIELDS = [
    "evidence_id",
    "canonical_key",
    "pmid",
    "pmcid",
    "doi",
    "title",
    "year",
    "journal",
    "authors",
    "abstract",
    "sources",
    "provenance",
    "license",
    "fulltext_status",
    "fulltext_format",
    "fulltext_path",
    "xml_path",
    "text_path",
    "pdf_path",
    "primary_url",
    "source_dataset",
    "source_record_id",
    "cited_by",
    "tags",
]


def export_evidence_index(
    *,
    db_path: Path,
    fulltext_dir: Path,
    output_path: Path,
    scholar_master: Path | None = None,
) -> dict[str, int]:
    rows: dict[str, dict[str, str]] = {}
    stats = {
        "literai_rows": 0,
        "scholar_rows": 0,
        "merged_rows": 0,
        "without_stable_id": 0,
    }

    for row in literai_rows(db_path, fulltext_dir):
        key = canonical_key(row)
        if not key:
            stats["without_stable_id"] += 1
            continue
        rows[key] = merge_evidence(rows.get(key), row)
        stats["literai_rows"] += 1

    if scholar_master and scholar_master.exists():
        for row in scholar_rows(scholar_master):
            key = canonical_key(row)
            if not key:
                stats["without_stable_id"] += 1
                continue
            rows[key] = merge_evidence(rows.get(key), row)
            stats["scholar_rows"] += 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sorted_rows = sorted(rows.values(), key=lambda item: (sort_year(item), item.get("pmid", ""), item.get("doi", "")))
    write_csv(output_path, sorted_rows)
    stats["merged_rows"] = len(sorted_rows)
    return stats


def literai_rows(db_path: Path, fulltext_dir: Path) -> list[dict[str, str]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = []
    for row in conn.execute(
        """
        SELECT p.id, p.source, p.source_id, p.title, p.abstract, p.journal,
               p.publication_date, p.doi, p.authors_json, p.url,
               f.pmcid, f.full_text_status, f.license,
               d.local_path
        FROM papers p
        LEFT JOIN full_text_links f ON f.paper_id = p.id
        LEFT JOIN full_text_files d ON d.paper_id = p.id
        ORDER BY p.id
        """
    ):
        pmid = row["source_id"] if row["source"] == "pubmed" else ""
        pmcid = normalize_pmcid(row["pmcid"] or "")
        xml_path = find_xml_path(fulltext_dir, pmcid)
        fulltext_path = xml_path or normalize_path(row["local_path"] or "")
        fulltext_format = "nxml" if xml_path and xml_path.lower().endswith(".nxml") else "xml" if xml_path else ""
        rows.append(
            normalize_evidence_row(
                {
                    "evidence_id": f"literai:{row['source']}:{row['source_id']}",
                    "pmid": pmid,
                    "pmcid": pmcid,
                    "doi": row["doi"] or "",
                    "title": row["title"] or "",
                    "year": year_from_date(row["publication_date"] or ""),
                    "journal": row["journal"] or "",
                    "authors": authors_from_json(row["authors_json"] or "[]"),
                    "abstract": row["abstract"] or "",
                    "sources": row["source"] or "literai",
                    "provenance": "literai",
                    "license": row["license"] or "",
                    "fulltext_status": row["full_text_status"] or "",
                    "fulltext_format": fulltext_format,
                    "fulltext_path": fulltext_path,
                    "xml_path": xml_path,
                    "text_path": "",
                    "pdf_path": "",
                    "primary_url": row["url"] or "",
                    "source_dataset": normalize_path(db_path),
                    "source_record_id": str(row["id"]),
                    "cited_by": "",
                    "tags": "",
                }
            )
        )
    return rows


def scholar_rows(master_path: Path) -> list[dict[str, str]]:
    scholar_root = master_path.parent.parent
    rows = []
    for source in read_csv(master_path):
        pmid = source.get("pmid", "").strip()
        doi = source.get("doi", "").strip()
        if not pmid and not doi:
            rows.append(normalize_evidence_row({"source_record_id": source.get("paper_id", ""), "provenance": "scholar_search"}))
            continue
        text_path = absolute_child_path(scholar_root, source.get("fulltext_path", ""))
        pdf_path = absolute_child_path(scholar_root, source.get("pdf_path", ""))
        has_fulltext = source.get("has_fulltext_txt") == "yes" and bool(text_path)
        rows.append(
            normalize_evidence_row(
                {
                    "evidence_id": f"scholar-search:{source.get('paper_id', '')}",
                    "pmid": pmid,
                    "pmcid": normalize_pmcid(source.get("pmcid", "")),
                    "doi": doi,
                    "title": source.get("title", ""),
                    "year": source.get("year", ""),
                    "journal": source.get("journal", ""),
                    "authors": source.get("authors", ""),
                    "abstract": source.get("abstract", ""),
                    "sources": source.get("sources_found", "scholar_search"),
                    "provenance": "scholar_search",
                    "license": source.get("oa_status_unpaywall", ""),
                    "fulltext_status": source.get("fulltext_status", "") if has_fulltext else "no_fulltext_txt",
                    "fulltext_format": "txt" if has_fulltext else "",
                    "fulltext_path": text_path if has_fulltext else "",
                    "xml_path": "",
                    "text_path": text_path if has_fulltext else "",
                    "pdf_path": pdf_path,
                    "primary_url": source.get("primary_url", "") or source.get("open_access_url", ""),
                    "source_dataset": normalize_path(master_path),
                    "source_record_id": source.get("paper_id", ""),
                    "cited_by": source.get("cited_by", ""),
                    "tags": source.get("auto_classification", ""),
                }
            )
        )
    return rows


def merge_evidence(existing: dict[str, str] | None, incoming: dict[str, str]) -> dict[str, str]:
    if existing is None:
        merged = normalize_evidence_row(incoming)
        merged["canonical_key"] = canonical_key(merged)
        return merged

    merged = dict(existing)
    prefer_if_empty = [
        "pmid",
        "pmcid",
        "doi",
        "title",
        "year",
        "journal",
        "authors",
        "abstract",
        "license",
        "primary_url",
        "cited_by",
        "tags",
    ]
    for field in prefer_if_empty:
        if not merged.get(field) and incoming.get(field):
            merged[field] = incoming[field]

    for field in ["sources", "provenance", "source_dataset", "source_record_id"]:
        merged[field] = join_unique(merged.get(field, ""), incoming.get(field, ""))

    # Prefer structured XML/NXML as primary full text, but keep TXT as fallback.
    if incoming.get("xml_path") and not merged.get("xml_path"):
        merged["xml_path"] = incoming["xml_path"]
    if incoming.get("text_path") and not merged.get("text_path"):
        merged["text_path"] = incoming["text_path"]
    if incoming.get("pdf_path") and not merged.get("pdf_path"):
        merged["pdf_path"] = incoming["pdf_path"]

    if merged.get("xml_path"):
        merged["fulltext_path"] = merged["xml_path"]
        merged["fulltext_format"] = "nxml" if merged["xml_path"].lower().endswith(".nxml") else "xml"
    elif merged.get("text_path"):
        merged["fulltext_path"] = merged["text_path"]
        merged["fulltext_format"] = "txt"
    elif incoming.get("fulltext_path") and not merged.get("fulltext_path"):
        merged["fulltext_path"] = incoming["fulltext_path"]
        merged["fulltext_format"] = incoming.get("fulltext_format", "")

    merged["fulltext_status"] = best_status(merged.get("fulltext_status", ""), incoming.get("fulltext_status", ""))
    merged["canonical_key"] = canonical_key(merged)
    return normalize_evidence_row(merged)


def canonical_key(row: dict[str, str]) -> str:
    pmid = row.get("pmid", "").strip()
    doi = row.get("doi", "").strip().lower()
    pmcid = row.get("pmcid", "").strip()
    if pmid:
        return f"pmid:{pmid}"
    if doi:
        return f"doi:{doi}"
    if pmcid:
        return f"pmcid:{pmcid}"
    return ""


def normalize_evidence_row(row: dict[str, str]) -> dict[str, str]:
    normalized = {field: str(row.get(field, "") or "") for field in EVIDENCE_FIELDS}
    if normalized["pmcid"]:
        normalized["pmcid"] = normalize_pmcid(normalized["pmcid"])
    if not normalized["canonical_key"]:
        normalized["canonical_key"] = canonical_key(normalized)
    return normalized


def find_xml_path(fulltext_dir: Path, pmcid: str) -> str:
    if not pmcid or not fulltext_dir.exists():
        return ""
    candidates = list((fulltext_dir / pmcid).rglob("*.nxml")) + list((fulltext_dir / pmcid).rglob("*.xml"))
    if not candidates:
        candidates = [path for path in fulltext_dir.rglob("*.nxml") if pmcid in path.parts]
        candidates += [path for path in fulltext_dir.rglob("*.xml") if pmcid in path.parts]
    if not candidates:
        return ""
    return normalize_path(candidates[0])


def absolute_child_path(root: Path, value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    return normalize_path(path)


def normalize_path(value: str | Path) -> str:
    if not value:
        return ""
    return str(Path(value).resolve())


def normalize_pmcid(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    return value if value.upper().startswith("PMC") else f"PMC{value}"


def year_from_date(value: str) -> str:
    return value[:4] if len(value) >= 4 and value[:4].isdigit() else ""


def authors_from_json(value: str) -> str:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return ""
    if isinstance(parsed, list):
        return "; ".join(str(item) for item in parsed)
    return ""


def join_unique(left: str, right: str) -> str:
    values = []
    for chunk in [left, right]:
        for item in str(chunk or "").replace(",", ";").split(";"):
            item = item.strip()
            if item and item not in values:
                values.append(item)
    return "; ".join(values)


def best_status(left: str, right: str) -> str:
    order = ["", "no_fulltext_txt", "no_pmc_record", "pmc_available", "already_exists", "pmc_open_access"]
    if left not in order:
        order.append(left)
    if right not in order:
        order.append(right)
    return left if order.index(left) >= order.index(right) else right


def sort_year(row: dict[str, str]) -> int:
    year = row.get("year", "")
    return int(year) if year.isdigit() else 9999


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EVIDENCE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
