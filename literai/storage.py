from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Paper:
    source: str
    source_id: str
    title: str
    abstract: str | None = None
    journal: str | None = None
    publication_date: str | None = None
    doi: str | None = None
    authors: list[str] | None = None
    url: str | None = None
    raw: dict | None = None


@dataclass(frozen=True)
class FullTextCheck:
    source_id: str
    pmcid: str | None
    doi: str | None
    full_text_status: str
    license: str | None = None
    oa_package_url: str | None = None
    oa_pdf_url: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class FullTextDownload:
    source_id: str
    pmcid: str
    file_type: str
    source_url: str
    local_path: str
    sha256: str
    bytes_downloaded: int


class ReviewStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.migrate()

    def migrate(self) -> None:
        self.conn.executescript(
            """
            PRAGMA journal_mode = WAL;
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS papers (
                id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                title TEXT NOT NULL,
                abstract TEXT,
                journal TEXT,
                publication_date TEXT,
                doi TEXT,
                authors_json TEXT,
                url TEXT,
                raw_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(source, source_id)
            );

            CREATE TABLE IF NOT EXISTS searches (
                id INTEGER PRIMARY KEY,
                strategy_name TEXT,
                mode TEXT,
                source TEXT NOT NULL,
                query TEXT NOT NULL,
                query_translation TEXT,
                result_count INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS search_results (
                search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                rank INTEGER NOT NULL,
                match_level TEXT,
                match_reasons_json TEXT,
                PRIMARY KEY (search_id, paper_id)
            );

            CREATE TABLE IF NOT EXISTS full_text_links (
                paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
                pmcid TEXT,
                doi TEXT,
                full_text_status TEXT NOT NULL,
                license TEXT,
                oa_package_url TEXT,
                oa_pdf_url TEXT,
                error TEXT,
                checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS full_text_files (
                id INTEGER PRIMARY KEY,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                pmcid TEXT NOT NULL,
                file_type TEXT NOT NULL,
                source_url TEXT NOT NULL,
                local_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                bytes_downloaded INTEGER NOT NULL,
                downloaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(paper_id, file_type, source_url)
            );
            """
        )
        self._ensure_column("searches", "strategy_name", "TEXT")
        self._ensure_column("searches", "mode", "TEXT")
        self._ensure_column("searches", "query_translation", "TEXT")
        self._ensure_column("search_results", "match_level", "TEXT")
        self._ensure_column("search_results", "match_reasons_json", "TEXT")
        self.conn.commit()

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def save_search(
        self,
        source: str,
        query: str,
        papers: Iterable[Paper],
        result_count: int,
        *,
        strategy_name: str | None = None,
        mode: str | None = None,
        query_translation: str | None = None,
        matches: dict[str, tuple[str, list[str]]] | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO searches(strategy_name, mode, source, query, query_translation, result_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (strategy_name, mode, source, query, query_translation, result_count),
        )
        search_id = int(cur.lastrowid)

        for rank, paper in enumerate(papers, start=1):
            paper_id = self.upsert_paper(paper)
            match_level, match_reasons = (matches or {}).get(paper.source_id, (None, []))
            self.conn.execute(
                """
                INSERT OR REPLACE INTO search_results(
                    search_id, paper_id, rank, match_level, match_reasons_json
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (search_id, paper_id, rank, match_level, json.dumps(match_reasons, ensure_ascii=False)),
            )

        self.conn.commit()
        return search_id

    def upsert_paper(self, paper: Paper) -> int:
        authors_json = json.dumps(paper.authors or [], ensure_ascii=False)
        raw_json = json.dumps(paper.raw or {}, ensure_ascii=False)
        self.conn.execute(
            """
            INSERT INTO papers(
                source, source_id, title, abstract, journal, publication_date,
                doi, authors_json, url, raw_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, source_id) DO UPDATE SET
                title = excluded.title,
                abstract = excluded.abstract,
                journal = excluded.journal,
                publication_date = excluded.publication_date,
                doi = excluded.doi,
                authors_json = excluded.authors_json,
                url = excluded.url,
                raw_json = excluded.raw_json,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                paper.source,
                paper.source_id,
                paper.title,
                paper.abstract,
                paper.journal,
                paper.publication_date,
                paper.doi,
                authors_json,
                paper.url,
                raw_json,
            ),
        )
        row = self.conn.execute(
            "SELECT id FROM papers WHERE source = ? AND source_id = ?",
            (paper.source, paper.source_id),
        ).fetchone()
        return int(row["id"])

    def latest_results(self, search_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT sr.rank, p.*
                     , sr.match_level
                     , sr.match_reasons_json
                FROM search_results sr
                JOIN papers p ON p.id = sr.paper_id
                WHERE sr.search_id = ?
                ORDER BY sr.rank
                """,
                (search_id,),
            )
        )

    def latest_search_id(self, strategy_name: str | None = None, mode: str | None = None) -> int:
        clauses = []
        params = []
        if strategy_name:
            clauses.append("strategy_name = ?")
            params.append(strategy_name)
        if mode:
            clauses.append("mode = ?")
            params.append(mode)
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        row = self.conn.execute(f"SELECT id FROM searches {where} ORDER BY id DESC LIMIT 1", params).fetchone()
        if row is None:
            raise ValueError("No matching search found")
        return int(row["id"])

    def save_full_text_checks(self, checks: Iterable[FullTextCheck]) -> None:
        for check in checks:
            row = self.conn.execute(
                "SELECT id FROM papers WHERE source = ? AND source_id = ?",
                ("pubmed", check.source_id),
            ).fetchone()
            if row is None:
                continue
            self.conn.execute(
                """
                INSERT INTO full_text_links(
                    paper_id, pmcid, doi, full_text_status, license,
                    oa_package_url, oa_pdf_url, error, checked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(paper_id) DO UPDATE SET
                    pmcid = excluded.pmcid,
                    doi = excluded.doi,
                    full_text_status = excluded.full_text_status,
                    license = excluded.license,
                    oa_package_url = excluded.oa_package_url,
                    oa_pdf_url = excluded.oa_pdf_url,
                    error = excluded.error,
                    checked_at = CURRENT_TIMESTAMP
                """,
                (
                    int(row["id"]),
                    check.pmcid,
                    check.doi,
                    check.full_text_status,
                    check.license,
                    check.oa_package_url,
                    check.oa_pdf_url,
                    check.error,
                ),
            )
        self.conn.commit()

    def full_text_results(self, search_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT sr.rank, p.source_id, p.title, p.url, f.*
                FROM search_results sr
                JOIN papers p ON p.id = sr.paper_id
                LEFT JOIN full_text_links f ON f.paper_id = p.id
                WHERE sr.search_id = ?
                ORDER BY sr.rank
                """,
                (search_id,),
            )
        )

    def open_access_links_for_search(self, search_id: int, limit: int | None = None) -> list[sqlite3.Row]:
        sql = """
            SELECT sr.rank, p.id AS paper_id, p.source_id, p.title, f.pmcid,
                   f.license, f.oa_package_url, f.oa_pdf_url
            FROM search_results sr
            JOIN papers p ON p.id = sr.paper_id
            JOIN full_text_links f ON f.paper_id = p.id
            LEFT JOIN full_text_files d
              ON d.paper_id = p.id
             AND d.file_type = 'pmc_oa_package_tgz'
             AND d.source_url IN (
                f.oa_package_url,
                replace(f.oa_package_url, '/pub/pmc/', '/pub/pmc/deprecated/')
             )
            WHERE sr.search_id = ?
              AND f.full_text_status = 'pmc_open_access'
              AND f.oa_package_url IS NOT NULL
              AND d.id IS NULL
            ORDER BY sr.rank
        """
        params: list = [search_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return list(self.conn.execute(sql, params))

    def save_full_text_downloads(self, downloads: Iterable[FullTextDownload]) -> None:
        for download in downloads:
            row = self.conn.execute(
                "SELECT id FROM papers WHERE source = ? AND source_id = ?",
                ("pubmed", download.source_id),
            ).fetchone()
            if row is None:
                continue
            self.conn.execute(
                """
                INSERT INTO full_text_files(
                    paper_id, pmcid, file_type, source_url, local_path,
                    sha256, bytes_downloaded, downloaded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(paper_id, file_type, source_url) DO UPDATE SET
                    local_path = excluded.local_path,
                    sha256 = excluded.sha256,
                    bytes_downloaded = excluded.bytes_downloaded,
                    downloaded_at = CURRENT_TIMESTAMP
                """,
                (
                    int(row["id"]),
                    download.pmcid,
                    download.file_type,
                    download.source_url,
                    download.local_path,
                    download.sha256,
                    download.bytes_downloaded,
                ),
            )
        self.conn.commit()
