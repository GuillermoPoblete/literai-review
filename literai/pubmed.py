from __future__ import annotations

import json
import ssl
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from .storage import Paper


EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


class PubMedClient:
    source = "pubmed"

    def __init__(self, email: str | None = None, api_key: str | None = None, insecure_ssl: bool = False) -> None:
        self.email = email
        self.api_key = api_key
        self.ssl_context = ssl._create_unverified_context() if insecure_ssl else None

    def search(self, query: str, retmax: int = 200) -> tuple[int, list[Paper]]:
        count, papers, _translation = self.search_with_translation(query, retmax)
        return count, papers

    def search_with_translation(self, query: str, retmax: int = 200) -> tuple[int, list[Paper], str | None]:
        params = {
            "db": "pubmed",
            "term": query,
            "retmode": "json",
            "retmax": str(retmax),
            "sort": "relevance",
        }
        data = self._get_json("esearch.fcgi", params)
        result = data["esearchresult"]
        count = int(result["count"])
        ids = result.get("idlist", [])
        translation = result.get("querytranslation")
        if not ids:
            return count, [], translation
        return count, self.fetch(ids), translation

    def fetch(self, pmids: list[str]) -> list[Paper]:
        xml_text = self._get_text(
            "efetch.fcgi",
            {
                "db": "pubmed",
                "id": ",".join(pmids),
                "retmode": "xml",
            },
        )
        root = ET.fromstring(xml_text)
        papers = []
        for article in root.findall(".//PubmedArticle"):
            paper = self._parse_article(article)
            if paper:
                papers.append(paper)
        return papers

    def _parse_article(self, node: ET.Element) -> Paper | None:
        pmid = _text(node, ".//MedlineCitation/PMID")
        title = _text(node, ".//Article/ArticleTitle")
        if not pmid or not title:
            return None

        abstract_parts = [
            "".join(part.itertext()).strip()
            for part in node.findall(".//Article/Abstract/AbstractText")
            if "".join(part.itertext()).strip()
        ]
        journal = _text(node, ".//Article/Journal/Title")
        pub_date = _publication_date(node)
        doi = _article_id(node, "doi")
        authors = _authors(node)
        return Paper(
            source=self.source,
            source_id=pmid,
            title=title,
            abstract="\n".join(abstract_parts) if abstract_parts else None,
            journal=journal,
            publication_date=pub_date,
            doi=doi,
            authors=authors,
            url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            raw={"pmid": pmid},
        )

    def _get_json(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        return json.loads(self._get_text(endpoint, {**params, "retmode": params.get("retmode", "json")}))

    def _get_text(self, endpoint: str, params: dict[str, str]) -> str:
        if self.email:
            params["email"] = self.email
        if self.api_key:
            params["api_key"] = self.api_key
        url = f"{EUTILS}/{endpoint}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": "literai-review/0.1"})
        with urllib.request.urlopen(req, timeout=60, context=self.ssl_context) as response:
            return response.read().decode("utf-8")


def _text(node: ET.Element, path: str) -> str | None:
    found = node.find(path)
    if found is None:
        return None
    value = "".join(found.itertext()).strip()
    return value or None


def _article_id(node: ET.Element, id_type: str) -> str | None:
    for article_id in node.findall(".//PubmedData/ArticleIdList/ArticleId"):
        if article_id.attrib.get("IdType") == id_type and article_id.text:
            return article_id.text.strip()
    return None


def _authors(node: ET.Element) -> list[str]:
    names = []
    for author in node.findall(".//Article/AuthorList/Author"):
        collective = _text(author, "CollectiveName")
        if collective:
            names.append(collective)
            continue
        last = _text(author, "LastName")
        fore = _text(author, "ForeName")
        if last and fore:
            names.append(f"{fore} {last}")
        elif last:
            names.append(last)
    return names


def _publication_date(node: ET.Element) -> str | None:
    date = node.find(".//Article/Journal/JournalIssue/PubDate")
    if date is None:
        return None
    year = _text(date, "Year")
    month = _text(date, "Month")
    day = _text(date, "Day")
    parts = [part for part in [year, month, day] if part]
    if parts:
        return "-".join(parts)
    return _text(date, "MedlineDate")
