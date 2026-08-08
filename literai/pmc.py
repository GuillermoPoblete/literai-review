from __future__ import annotations

import hashlib
import json
import tarfile
import ftplib
import ssl
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.error import HTTPError, URLError

from .storage import FullTextCheck, FullTextDownload


ID_CONVERTER_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
OA_SERVICE_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi"


class PMCClient:
    def __init__(self, insecure_ssl: bool = False) -> None:
        self.ssl_context = ssl._create_unverified_context() if insecure_ssl else None

    def check_pmids(self, pmids: list[str], batch_size: int = 50) -> list[FullTextCheck]:
        records = self._convert_ids(pmids, batch_size=batch_size)
        by_pmid = {str(record.get("pmid")): record for record in records if record.get("pmid")}
        checks = []
        for pmid in pmids:
            record = by_pmid.get(pmid, {})
            pmcid = record.get("pmcid")
            doi = record.get("doi")
            if not pmcid:
                checks.append(
                    FullTextCheck(
                        source_id=pmid,
                        pmcid=None,
                        doi=doi,
                        full_text_status="no_pmc_record",
                    )
                )
                continue
            checks.append(self._check_oa(pmid=pmid, pmcid=pmcid, doi=doi))
            time.sleep(0.15)
        return checks

    def download_oa_package(
        self,
        *,
        source_id: str,
        pmcid: str,
        url: str,
        output_dir: str | Path,
    ) -> FullTextDownload:
        paper_dir = Path(output_dir) / pmcid
        paper_dir.mkdir(parents=True, exist_ok=True)
        archive_path = paper_dir / f"{pmcid}.tar.gz"

        sha256 = hashlib.sha256()
        bytes_downloaded = 0
        download_url = url
        last_error: Exception | None = None
        for candidate_url in _download_url_candidates(url):
            sha256 = hashlib.sha256()
            bytes_downloaded = 0
            try:
                with archive_path.open("wb") as handle:
                    if candidate_url.startswith("ftp://"):
                        bytes_downloaded = _download_ftp(candidate_url, handle, sha256)
                    else:
                        bytes_downloaded = _download_http(candidate_url, handle, sha256, self.ssl_context)
                download_url = candidate_url
                break
            except (ftplib.Error, HTTPError, URLError) as exc:
                last_error = exc
                if archive_path.exists():
                    archive_path.unlink()
        else:
            raise RuntimeError(f"Could not download {url}: {last_error}") from last_error

        extract_dir = paper_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        self._safe_extract_tar(archive_path, extract_dir)

        return FullTextDownload(
            source_id=source_id,
            pmcid=pmcid,
            file_type="pmc_oa_package_tgz",
            source_url=download_url,
            local_path=str(archive_path),
            sha256=sha256.hexdigest(),
            bytes_downloaded=bytes_downloaded,
        )

    def _convert_ids(self, pmids: list[str], batch_size: int) -> list[dict]:
        records = []
        for index in range(0, len(pmids), batch_size):
            chunk = pmids[index : index + batch_size]
            params = {"ids": ",".join(chunk), "format": "json"}
            data = self._get_json(ID_CONVERTER_URL, params)
            records.extend(data.get("records", []))
            time.sleep(0.4)
        return records

    def _check_oa(self, pmid: str, pmcid: str, doi: str | None) -> FullTextCheck:
        text = self._get_text(OA_SERVICE_URL, {"id": pmcid})
        root = ET.fromstring(text)
        record = root.find(".//record")
        links = root.findall(".//link")
        error = root.find(".//error")

        package_url = None
        pdf_url = None
        for link in links:
            attrs = link.attrib
            if attrs.get("format") == "tgz":
                package_url = attrs.get("href")
            elif attrs.get("format") == "pdf":
                pdf_url = attrs.get("href")

        if record is not None and links:
            return FullTextCheck(
                source_id=pmid,
                pmcid=pmcid,
                doi=doi,
                full_text_status="pmc_open_access",
                license=record.attrib.get("license"),
                oa_package_url=package_url,
                oa_pdf_url=pdf_url,
            )

        return FullTextCheck(
            source_id=pmid,
            pmcid=pmcid,
            doi=doi,
            full_text_status="pmc_available",
            error=error.attrib.get("code") if error is not None else "no_oa_links",
        )

    def _get_json(self, url: str, params: dict[str, str]) -> dict:
        return json.loads(self._get_text(url, params))

    def _get_text(self, url: str, params: dict[str, str]) -> str:
        full_url = f"{url}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(full_url, headers={"User-Agent": "literai-review/0.1"})
        with urllib.request.urlopen(req, timeout=60, context=self.ssl_context) as response:
            return response.read().decode("utf-8")

    def _safe_extract_tar(self, archive_path: Path, extract_dir: Path) -> None:
        base = extract_dir.resolve()
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                target = (extract_dir / member.name).resolve()
                if base != target and base not in target.parents:
                    raise ValueError(f"Unsafe path in archive: {member.name}")
            archive.extractall(extract_dir)


def _download_http(url: str, handle, sha256: "hashlib._Hash", ssl_context) -> int:
    bytes_downloaded = 0
    req = urllib.request.Request(url, headers={"User-Agent": "literai-review/0.1"})
    with urllib.request.urlopen(req, timeout=120, context=ssl_context) as response:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            handle.write(chunk)
            sha256.update(chunk)
            bytes_downloaded += len(chunk)
    return bytes_downloaded


def _download_ftp(url: str, handle, sha256: "hashlib._Hash") -> int:
    parsed = urllib.parse.urlparse(url)
    directory = str(Path(parsed.path).parent).replace("\\", "/")
    filename = Path(parsed.path).name
    bytes_downloaded = 0

    def write_chunk(chunk: bytes) -> None:
        nonlocal bytes_downloaded
        handle.write(chunk)
        sha256.update(chunk)
        bytes_downloaded += len(chunk)

    with ftplib.FTP(parsed.hostname or "", timeout=120) as ftp:
        ftp.login()
        ftp.cwd(directory)
        ftp.retrbinary(f"RETR {filename}", write_chunk, blocksize=1024 * 1024)
    return bytes_downloaded


def _download_url_candidates(url: str) -> list[str]:
    candidates = [url]
    deprecated = url.replace("/pub/pmc/", "/pub/pmc/deprecated/", 1)
    if deprecated != url:
        candidates.append(deprecated)
    return candidates
