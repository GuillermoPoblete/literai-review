from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

from .evidence import export_evidence_index
from .pmc import PMCClient
from .pubmed import PubMedClient
from .storage import ReviewStore
from .strategy import SearchStrategy, StrategyTranslator, classify_papers


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="LiterAI systematic literature review MVP")
    subparsers = parser.add_subparsers(dest="command", required=True)

    search_parser = subparsers.add_parser("pubmed-search", help="Search PubMed and persist results")
    search_parser.add_argument("--query", default=None)
    search_parser.add_argument("--query-file", default=None, help="Read the PubMed query from a UTF-8 text file")
    search_parser.add_argument("--db", default="data/literai.sqlite")
    search_parser.add_argument("--retmax", type=int, default=200)
    search_parser.add_argument("--csv", default=None, help="Optional CSV export path")
    search_parser.add_argument("--email", default=os.getenv("NCBI_EMAIL"))
    search_parser.add_argument("--api-key", default=os.getenv("NCBI_API_KEY"))
    search_parser.add_argument(
        "--insecure-ssl",
        action="store_true",
        help="Retry-friendly option for local environments with custom/self-signed certificate chains.",
    )

    strategy_parser = subparsers.add_parser("run-strategy", help="Run a provider-aware search strategy")
    strategy_parser.add_argument("strategy")
    strategy_parser.add_argument("--source", default="pubmed")
    strategy_parser.add_argument("--mode", default="broad")
    strategy_parser.add_argument("--db", default="data/literai.sqlite")
    strategy_parser.add_argument("--retmax", type=int, default=300)
    strategy_parser.add_argument("--csv", default=None, help="Optional CSV export path")
    strategy_parser.add_argument("--email", default=os.getenv("NCBI_EMAIL"))
    strategy_parser.add_argument("--api-key", default=os.getenv("NCBI_API_KEY"))
    strategy_parser.add_argument(
        "--insecure-ssl",
        action="store_true",
        help="Retry-friendly option for local environments with custom/self-signed certificate chains.",
    )

    pmc_parser = subparsers.add_parser("check-pmc", help="Check PMC and PMC Open Access availability")
    pmc_parser.add_argument("--search-id", type=int, default=None)
    pmc_parser.add_argument("--strategy-name", default=None)
    pmc_parser.add_argument("--mode", default=None)
    pmc_parser.add_argument("--db", default="data/literai.sqlite")
    pmc_parser.add_argument("--csv", default=None, help="Optional CSV export path")
    pmc_parser.add_argument(
        "--insecure-ssl",
        action="store_true",
        help="Retry-friendly option for local environments with custom/self-signed certificate chains.",
    )

    download_parser = subparsers.add_parser("download-pmc-open-access", help="Download PMC Open Access packages")
    download_parser.add_argument("--search-id", type=int, default=None)
    download_parser.add_argument("--strategy-name", default=None)
    download_parser.add_argument("--mode", default=None)
    download_parser.add_argument("--db", default="data/literai.sqlite")
    download_parser.add_argument("--output-dir", default="data/fulltext")
    download_parser.add_argument("--limit", type=int, default=None)
    download_parser.add_argument("--delay-seconds", type=float, default=1.0)
    download_parser.add_argument(
        "--insecure-ssl",
        action="store_true",
        help="Retry-friendly option for local environments with custom/self-signed certificate chains.",
    )

    evidence_parser = subparsers.add_parser("export-evidence-index", help="Export the normalized Evidence Hub index")
    evidence_parser.add_argument("--db", default="data/literai.sqlite")
    evidence_parser.add_argument("--fulltext-dir", default="data/fulltext")
    evidence_parser.add_argument("--scholar-master", default=None, help="Optional external scholar-search master CSV to merge")
    evidence_parser.add_argument("--output", default="data/evidence_index.csv")

    args = parser.parse_args()
    if args.command == "pubmed-search":
        run_pubmed_search(args)
    elif args.command == "run-strategy":
        run_strategy(args)
    elif args.command == "check-pmc":
        check_pmc(args)
    elif args.command == "download-pmc-open-access":
        download_pmc_open_access(args)
    elif args.command == "export-evidence-index":
        export_evidence(args)


def run_pubmed_search(args: argparse.Namespace) -> None:
    if args.query_file:
        args.query = Path(args.query_file).read_text(encoding="utf-8").strip()
    if not args.query:
        raise ValueError("Provide --query or --query-file")

    client = PubMedClient(email=args.email, api_key=args.api_key, insecure_ssl=args.insecure_ssl)
    count, papers, query_translation = client.search_with_translation(args.query, retmax=args.retmax)
    store = ReviewStore(args.db)
    search_id = store.save_search(client.source, args.query, papers, count, query_translation=query_translation)
    rows = store.latest_results(search_id)

    print(f"Search ID: {search_id}")
    print(f"PubMed reported results: {count}")
    print(f"Persisted papers in this run: {len(rows)}")
    print()
    for row in rows:
        date = row["publication_date"] or "n/d"
        print(f'{row["rank"]:>3}. PMID {row["source_id"]} | {date} | {row["title"]}')
        print(f'     {row["url"]}')

    if args.csv:
        export_csv(Path(args.csv), rows)
        print()
        print(f"CSV exported: {args.csv}")


def run_strategy(args: argparse.Namespace) -> None:
    strategy = SearchStrategy.load(args.strategy)
    translated = StrategyTranslator().translate(strategy, args.source, args.mode)

    if translated.source != "pubmed":
        raise ValueError(f"Source '{translated.source}' is not implemented yet")

    client = PubMedClient(email=args.email, api_key=args.api_key, insecure_ssl=args.insecure_ssl)
    count, papers, query_translation = client.search_with_translation(translated.query, retmax=args.retmax)
    matches = classify_papers(strategy, papers)

    store = ReviewStore(args.db)
    search_id = store.save_search(
        client.source,
        translated.query,
        papers,
        count,
        strategy_name=strategy.name,
        mode=translated.mode,
        query_translation=query_translation,
        matches=matches,
    )
    rows = store.latest_results(search_id)

    print(f"Strategy: {strategy.name}")
    print(f"Mode: {translated.mode}")
    print(f"Source: {translated.source}")
    print(f"Search ID: {search_id}")
    print(f"Reported results: {count}")
    print(f"Persisted papers in this run: {len(rows)}")
    print()
    print("Match levels:")
    for level, total in summarize_match_levels(rows).items():
        print(f"  {level}: {total}")
    print()
    for row in rows:
        date = row["publication_date"] or "n/d"
        match_level = row["match_level"] or "n/d"
        print(f'{row["rank"]:>3}. PMID {row["source_id"]} | {date} | {match_level} | {row["title"]}')
        print(f'     {row["url"]}')

    if args.csv:
        export_csv(Path(args.csv), rows)
        print()
        print(f"CSV exported: {args.csv}")


def summarize_match_levels(rows: list) -> dict[str, int]:
    summary: dict[str, int] = {}
    for row in rows:
        level = row["match_level"] or "unclassified"
        summary[level] = summary.get(level, 0) + 1
    return dict(sorted(summary.items(), key=lambda item: item[0]))


def check_pmc(args: argparse.Namespace) -> None:
    store = ReviewStore(args.db)
    search_id = args.search_id or store.latest_search_id(args.strategy_name, args.mode)
    rows = store.latest_results(search_id)
    pmids = [row["source_id"] for row in rows]

    client = PMCClient(insecure_ssl=args.insecure_ssl)
    checks = client.check_pmids(pmids)
    store.save_full_text_checks(checks)
    results = store.full_text_results(search_id)

    print(f"Search ID: {search_id}")
    print(f"Papers checked: {len(results)}")
    print()
    print("Full text status:")
    for status, total in summarize_full_text_status(results).items():
        print(f"  {status}: {total}")

    if args.csv:
        export_pmc_csv(Path(args.csv), results)
        print()
        print(f"CSV exported: {args.csv}")


def download_pmc_open_access(args: argparse.Namespace) -> None:
    store = ReviewStore(args.db)
    search_id = args.search_id or store.latest_search_id(args.strategy_name, args.mode)
    candidates = store.open_access_links_for_search(search_id, limit=args.limit)

    client = PMCClient(insecure_ssl=args.insecure_ssl)
    downloads = []
    failures = 0
    for row in candidates:
        print(f'Downloading PMID {row["source_id"]} | {row["pmcid"]} | {row["title"]}')
        try:
            download = client.download_oa_package(
                source_id=row["source_id"],
                pmcid=row["pmcid"],
                url=row["oa_package_url"],
                output_dir=args.output_dir,
            )
            downloads.append(download)
            print(f"  saved: {download.local_path}")
            print(f"  bytes: {download.bytes_downloaded}")
            print(f"  sha256: {download.sha256}")
        except Exception as exc:
            failures += 1
            print(f"  failed: {exc}")
        if args.delay_seconds > 0:
            time.sleep(args.delay_seconds)

    store.save_full_text_downloads(downloads)
    print()
    print(f"Search ID: {search_id}")
    print(f"Downloaded packages: {len(downloads)}")
    print(f"Failures: {failures}")


def export_evidence(args: argparse.Namespace) -> None:
    stats = export_evidence_index(
        db_path=Path(args.db),
        fulltext_dir=Path(args.fulltext_dir),
        scholar_master=Path(args.scholar_master) if args.scholar_master else None,
        output_path=Path(args.output),
    )
    print(f"LiterAI evidence rows: {stats['literai_rows']}")
    print(f"External scholar rows: {stats['scholar_rows']}")
    print(f"Rows without stable id skipped: {stats['without_stable_id']}")
    print(f"Merged evidence rows: {stats['merged_rows']}")
    print(f"Evidence index: {args.output}")


def summarize_full_text_status(rows: list) -> dict[str, int]:
    summary: dict[str, int] = {}
    for row in rows:
        status = row["full_text_status"] or "unchecked"
        summary[status] = summary.get(status, 0) + 1
    return dict(sorted(summary.items(), key=lambda item: item[0]))


def export_csv(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["rank", "pmid", "publication_date", "match_level", "match_reasons", "title", "journal", "doi", "url"])
        for row in rows:
            writer.writerow(
                [
                    row["rank"],
                    row["source_id"],
                    row["publication_date"],
                    row["match_level"] if "match_level" in row.keys() else None,
                    row["match_reasons_json"] if "match_reasons_json" in row.keys() else None,
                    row["title"],
                    row["journal"],
                    row["doi"],
                    row["url"],
                ]
            )


def export_pmc_csv(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "rank",
                "pmid",
                "pmcid",
                "doi",
                "full_text_status",
                "license",
                "oa_package_url",
                "oa_pdf_url",
                "error",
                "title",
                "pubmed_url",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["rank"],
                    row["source_id"],
                    row["pmcid"],
                    row["doi"],
                    row["full_text_status"],
                    row["license"],
                    row["oa_package_url"],
                    row["oa_pdf_url"],
                    row["error"],
                    row["title"],
                    row["url"],
                ]
            )


if __name__ == "__main__":
    main()
