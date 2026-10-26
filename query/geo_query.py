from __future__ import annotations

import re
import csv
import io
import json
import time
import logging
import requests
import pandas as pd
from Bio import Entrez
from pathlib import Path
from typing import Dict, List

import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))
import settings

Entrez.email = settings.NCBI_EMAIL
Entrez.api_key = settings.NCBI_API_KEY

# Bio.Entrez uses urllib under the hood and sets no socket timeout, so a stalled
# SRA connection can hang a worker forever (see Stage 4 SRX/SRR fetch). Give all
# urllib-based Entrez calls a default timeout so they raise socket.timeout and
# fall into the existing retry logic instead of blocking indefinitely.
import socket
socket.setdefaulttimeout(60)

DEFAULT_GSM_SCHEMA = {
    "multi_fields": {
        "characteristics": [],
        "extract_protocol": [],
        "treatment_protocol": [],
        "data_processing": [],
        "series_ids": [],
        "relations": [],
        "supplementary_files": [],
    },
    "single_fields": {
        "title": "",
        "geo_accession": "",
        "status": "",
        "submission_date": "",
        "last_update_date": "",
        "type": "",
        "channel_count": "",
        "source_name": "",
        "organism": "",
        "taxid": "",
        "molecule": "",
        "description": "",
        "platform_id": "",
        "contact_name": "",
        "contact_email": "",
        "contact_laboratory": "",
        "contact_department": "",
        "contact_institute": "",
        "contact_address": "",
        "contact_city": "",
        "contact_state": "",
        "contact_zip_postal_code": "",
        "contact_country": "",
        "instrument_model": "",
        "library_selection": "",
        "library_source": "",
        "library_strategy": "",
        "growth_protocol": "",
        "label": "",
        "label_protocol": "",
        "hyb_protocol": "",
        "scan_protocol": "",
        "data_row_count": "",
    },
    "key_map": {
        "Sample_title": ("single", "title"),
        "Sample_geo_accession": ("single", "geo_accession"),
        "Sample_status": ("single", "status"),
        "Sample_submission_date": ("single", "submission_date"),
        "Sample_last_update_date": ("single", "last_update_date"),
        "Sample_type": ("single", "type"),
        "Sample_channel_count": ("single", "channel_count"),
        "Sample_source_name_ch1": ("single", "source_name"),
        "Sample_organism_ch1": ("single", "organism"),
        "Sample_taxid_ch1": ("single", "taxid"),
        "Sample_molecule_ch1": ("single", "molecule"),
        "Sample_description": ("single", "description"),
        "Sample_platform_id": ("single", "platform_id"),
        "Sample_contact_name": ("single", "contact_name"),
        "Sample_contact_email": ("single", "contact_email"),
        "Sample_contact_laboratory": ("single", "contact_laboratory"),
        "Sample_contact_department": ("single", "contact_department"),
        "Sample_contact_institute": ("single", "contact_institute"),
        "Sample_contact_address": ("single", "contact_address"),
        "Sample_contact_city": ("single", "contact_city"),
        "Sample_contact_state": ("single", "contact_state"),
        "Sample_contact_zip/postal_code": ("single", "contact_zip_postal_code"),
        "Sample_contact_country": ("single", "contact_country"),
        "Sample_instrument_model": ("single", "instrument_model"),
        "Sample_library_selection": ("single", "library_selection"),
        "Sample_library_source": ("single", "library_source"),
        "Sample_library_strategy": ("single", "library_strategy"),
        "Sample_growth_protocol_ch1": ("single", "growth_protocol"),
        "Sample_label_ch1": ("single", "label"),
        "Sample_label_protocol_ch1": ("single", "label_protocol"),
        "Sample_hyb_protocol": ("single", "hyb_protocol"),
        "Sample_scan_protocol": ("single", "scan_protocol"),
        "Sample_data_row_count": ("single", "data_row_count"),
        "Sample_characteristics_ch1": ("multi", "characteristics"),
        "Sample_extract_protocol_ch1": ("multi", "extract_protocol"),
        "Sample_treatment_protocol_ch1": ("multi", "treatment_protocol"),
        "Sample_data_processing": ("multi", "data_processing"),
        "Sample_series_id": ("multi", "series_ids"),
        "Sample_relation": ("multi", "relations"),
        "Sample_supplementary_file": ("multi", "supplementary_files"),
    },
}


DEFAULT_GSE_SCHEMA = {
    "single_fields": {
        "title": "",
        "geo_accession": "",
        "status": "",
        "submission_date": "",
        "last_update_date": "",
        "summary": "",
        "overall_design": "",
        "type": "",
        "platform_id": "",
        "contact_name": "",
        "contact_email": "",
        "contact_institute": "",
        "contact_address": "",
        "contact_city": "",
        "contact_state": "",
        "contact_zip_postal_code": "",
        "contact_country": "",
    },
    "multi_fields": {
        "sample_ids": [],
        "pubmed_ids": [],
        "supplementary_files": [],
        "contributors": [],
        "relations": [],
    },
    "key_map": {
        "Series_title":                   ("single", "title"),
        "Series_geo_accession":           ("single", "geo_accession"),
        "Series_status":                  ("single", "status"),
        "Series_submission_date":         ("single", "submission_date"),
        "Series_last_update_date":        ("single", "last_update_date"),
        "Series_summary":                 ("single", "summary"),
        "Series_overall_design":          ("single", "overall_design"),
        "Series_type":                    ("single", "type"),
        "Series_platform_id":             ("single", "platform_id"),
        "Series_contact_name":            ("single", "contact_name"),
        "Series_contact_email":           ("single", "contact_email"),
        "Series_contact_institute":       ("single", "contact_institute"),
        "Series_contact_address":         ("single", "contact_address"),
        "Series_contact_city":            ("single", "contact_city"),
        "Series_contact_state":           ("single", "contact_state"),
        "Series_contact_zip/postal_code": ("single", "contact_zip_postal_code"),
        "Series_contact_country":         ("single", "contact_country"),
        "Series_sample_id":               ("multi", "sample_ids"),
        "Series_pubmed_id":              ("multi", "pubmed_ids"),
        "Series_supplementary_file":      ("multi", "supplementary_files"),
        "Series_contributor":             ("multi", "contributors"),
        "Series_relation":                ("multi", "relations"),
    },
}

class GEO_Solver:
    """Split a mixed list of GEO IDs into GSE (series) and GSM (sample) groups."""

    def __init__(
            self,
            gse_cache_path: Path = None,
            gem_cache_path: Path = None,
            srx_srr_cache_path: Path = None,
            logger: logging.Logger = None,
        ):
        self.session = requests.Session()
        self.logger = logger or logging.getLogger(__name__)

        if gse_cache_path:
            self.query_df, self.cache_gse = self.load_gse_cache(gse_cache_path)
        else:
            self.query_df, self.cache_gse = pd.DataFrame(columns=["pubmed_id", "gse_id", "gsm_id"]), {}

        if gem_cache_path:
            self.cache_gsm = self.load_gsm_cache(gem_cache_path)
        else:
            self.cache_gsm = {}

        if srx_srr_cache_path:
            self.cache_srx_srr = self.load_srx_srr_cache(srx_srr_cache_path)
        else:
            self.cache_srx_srr = {}

    def load_gse_cache(self, cache_path: Path) -> tuple[pd.DataFrame, list[str]]:
        """Reconstruct query_df (pubmed_id, gse_id, gsm_id) from a GSE cache JSON."""
        with open(cache_path, "r") as f:
            cache: dict = json.load(f)
        rows = []
        for gse_id, info in cache.items():
            pubmed_ids = info.get("pubmed_ids") or []
            sample_ids = info.get("sample_ids") or []

            if sample_ids:
                for gsm in sample_ids:
                    rows.append({"pubmed_id": None, "gse_id": gse_id, "gsm_id": gsm})
            if pubmed_ids:
                for pmid in pubmed_ids:
                    rows.append({"pubmed_id": pmid, "gse_id": gse_id, "gsm_id": None})

            if not sample_ids and not pubmed_ids:
                rows.append({"pubmed_id": None, "gse_id": gse_id, "gsm_id": None})
        
        query_df = pd.DataFrame(rows, columns=["pubmed_id", "gse_id", "gsm_id"])
        return query_df, cache
    
    def load_gsm_cache(self, cache_path: Path) -> dict:
        """Load GSM cache from a JSON file."""
        with open(cache_path, "r") as f:
            cache: dict = json.load(f)
        return cache
    
    def load_srx_srr_cache(self, cache_path: Path) -> dict:
        """Load SRX-SRR cache from a JSON file."""
        with open(cache_path, "r") as f:
            cache: dict = json.load(f)
        return cache
    
    def get_srx_srr(self, gsm: str, retries: int = 3, backoff: float = 2.0) -> list:
        """Get (SRX, SRR) pairs for a given GSM, fetching from SRA if not cached."""
        if gsm in self.cache_srx_srr:
            return self.cache_srx_srr[gsm]

        results = []
        srxs = self.get_gsm_soft(gsm).get("srx_ids") or []
        if not srxs:
            self.cache_srx_srr[gsm] = [[None, None]]
            return [[None, None]]

        for srx_id in srxs:
            for attempt in range(1, retries + 1):
                try:
                    time.sleep(0.34)
                    handle = Entrez.esearch(db="sra", term=srx_id)
                    record = Entrez.read(handle)
                    handle.close()

                    if not record["IdList"]:
                        self.logger.warning(f"{gsm} | {srx_id} -> no SRA record found")
                        results.append([srx_id, None])
                        break

                    handle = Entrez.efetch(db="sra", id=record["IdList"][0], rettype="runinfo", retmode="text")
                    reader = csv.DictReader(io.StringIO(handle.read().decode("utf-8")))
                    handle.close()

                    srrs = [row["Run"] for row in reader if row.get("Run", "").startswith("SRR")]
                    if srrs:
                        self.logger.debug(f"{gsm} | {srx_id} -> {srrs}")
                        results.extend([[srx_id, srr] for srr in srrs])
                    else:
                        self.logger.warning(f"{gsm} | {srx_id} -> no SRR runs found")
                        results.append([srx_id, None])
                    break
                except Exception as e:
                    self.logger.warning(f"{gsm} | {srx_id}: error: {e}, attempt {attempt}/{retries}")
                    if attempt < retries:
                        time.sleep(backoff * attempt)
                    else:
                        self.logger.error(f"{gsm} | {srx_id}: failed after {retries} attempts")
                        results.append([srx_id, None])

        self.cache_srx_srr[gsm] = results
        self.logger.debug(f"{gsm} -> {len(results)} (SRX, SRR) pairs cached")
        return results

    def get_gsm_soft(self, gsm: str, retries: int = 3, backoff: float = 2.0) -> Dict:
        """Get GSM soft for a given GSM, fetching from GEO if not cached."""
        if gsm in self.cache_gsm:
            return self.cache_gsm[gsm]
        url = f"https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={gsm}&targ=self&form=text&view=full"
        for attempt in range(1, retries + 1):
            try:
                self.logger.debug(f"Fetching {gsm}...")
                time.sleep(0.34)
                resp = self.session.get(url, timeout=30)
                if resp.status_code == 200:
                    # GEO serves UTF-8 SOFT as geo/text without a charset, so
                    # requests otherwise decodes response.text as ISO-8859-1.
                    parsed = self._parse_gsm_soft(resp.content.decode("utf-8"))
                    self.cache_gsm[gsm] = parsed
                    return parsed
                self.logger.warning(f"{gsm}: HTTP {resp.status_code}, attempt {attempt}/{retries}")
            except Exception as e:
                self.logger.warning(f"{gsm}: error: {e}, attempt {attempt}/{retries}")
            if attempt < retries:
                time.sleep(backoff * attempt)
        self.logger.error(f"{gsm}: failed after {retries} attempts")
        return {}

    def get_gse_soft(self, gse: str, retries: int = 3, backoff: float = 2.0) -> Dict:
        """Get GSE soft for a given GSE accession, fetching from GEO if not cached."""
        if gse in self.cache_gse:
            return self.cache_gse[gse]
        url = f"https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={gse}&targ=self&form=text&view=full"
        for attempt in range(1, retries + 1):
            try:
                self.logger.debug(f"Fetching {gse}...")
                time.sleep(0.34)
                resp = self.session.get(url, timeout=30)
                if resp.status_code == 200:
                    parsed = self._parse_gse_soft(resp.content.decode("utf-8"))
                    self.cache_gse[gse] = parsed
                    return parsed
                self.logger.warning(f"{gse}: HTTP {resp.status_code}, attempt {attempt}/{retries}")
            except Exception as e:
                self.logger.warning(f"{gse}: error: {e}, attempt {attempt}/{retries}")
            if attempt < retries:
                time.sleep(backoff * attempt)
        self.logger.error(f"{gse}: failed after {retries} attempts")
        return {}

    def fetch_gse_from_pubmed(self, pmid: str, delay: float = 0.34, retries: int = 3, backoff: float = 2.0) -> list[tuple[str, str]]:
        """Query GEO for GSE accessions linked to each PubMed ID via NCBI eutils.

        Returns a dict mapping pubmed_id -> list of GSE accessions.
        Also extends self.gse_ids with any newly found GSE IDs.
        skip_pmids: pubmed IDs whose GSE links are already known in query_df — skipped entirely.
        """
        results = []
        base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

        gse_list: List[str] = []
        for attempt in range(1, retries + 1):
            try:
                # elink: pubmed -> gds (GEO DataSets)
                time.sleep(delay)
                link_url = (
                    f"{base}/elink.fcgi"
                    f"?dbfrom=pubmed&db=gds&id={pmid}&retmode=json"
                )
                resp = self.session.get(link_url, timeout=30)
                resp.raise_for_status()
                data = json.loads(resp.content.decode("utf-8", errors="replace"))

                linksets = data.get("linksets", [])
                gds_ids: List[str] = []
                for ls in linksets:
                    for lsdb in ls.get("linksetdbs", []):
                        if lsdb.get("dbto") == "gds":
                            gds_ids.extend(str(i) for i in lsdb.get("links", []))

                # esummary: resolve GDS UIDs -> GSE accessions
                for gds_uid in gds_ids:
                    time.sleep(delay)
                    summary_url = (
                        f"{base}/esummary.fcgi"
                        f"?db=gds&id={gds_uid}&retmode=json"
                    )
                    sresp = self.session.get(summary_url, timeout=30)
                    sresp.raise_for_status()
                    sdata = json.loads(sresp.content.decode("utf-8", errors="replace"))

                    for uid, doc in sdata.get("result", {}).items():
                        if uid == "uids":
                            continue
                        accession = doc.get("accession", "")
                        # keep only GSE series records
                        if re.match(r"GSE\d+", accession, re.IGNORECASE):
                            gse_list.append(accession)

                self.logger.debug(f"PMID {pmid} -> {gse_list if gse_list else '(none)'}")
                break  # success

            except Exception as e:
                self.logger.warning(f"PMID {pmid}: error: {e}, attempt {attempt}/{retries}")
                if attempt < retries:
                    time.sleep(backoff * attempt)
                else:
                    self.logger.error(f"PMID {pmid}: failed after {retries} attempts")

        # merge into instance GSE list (deduplicated)
        for gse in gse_list:
            results.append((gse, pmid))

        return results

    def fetch_gse_from_gsm(self, gsm) -> list[tuple[str, str]]:
        """Fetch GSE series for each GSM by parsing SOFT format. Returns [(GSE, GSM), ...].
        """
        results = []
        gsm_soft = self.get_gsm_soft(gsm)
        series_ids = gsm_soft.get("series_ids", [])
        if series_ids:
            for gse in series_ids:
                results.append((gse, gsm))
            self.logger.debug(f"{gsm} -> {', '.join(series_ids)}")
        else:
            self.logger.debug(f"{gsm}: no GSE found")
        return results

    @staticmethod
    def _parse_gsm_soft(text: str) -> Dict:
        """Parse GEO SOFT text for a GSM → dict of extra fields."""
        multi_fields = {k: [] for k in DEFAULT_GSM_SCHEMA["multi_fields"]}
        single_fields = {k: "" for k in DEFAULT_GSM_SCHEMA["single_fields"]}
        key_map = DEFAULT_GSM_SCHEMA["key_map"]

        for line in text.splitlines():
            if not line.startswith("!"):
                continue
            if "=" not in line:
                continue
            raw_key, _, value = line[1:].partition("=")
            key = raw_key.strip()
            value = value.strip()
            # GEO suffixes repeatable keys (e.g. Sample_supplementary_file_1);
            # fall back to the unsuffixed key for the key_map lookup.
            if key not in key_map:
                key = re.sub(r"_\d+$", "", key)
            if key not in key_map:
                continue
            kind, field = key_map[key]
            if kind == "single":
                single_fields[field] = value
            else:
                multi_fields[field].append(value)

        # Parse Sample_relation lines for SRX and BioSample accessions
        srx_ids: List[str] = []
        biosample = ""
        for line in text.splitlines():
            if not line.startswith("!Sample_relation"):
                continue
            value = line.split("=", 1)[1].strip()
            if "SRA:" in value:
                m = re.search(r"term=([A-Z0-9]+)", value)
                if m:
                    srx_ids.append(m.group(1))
            elif "BioSample:" in value:
                m = re.search(r"(SAMN\d+)", value)
                if m:
                    biosample = m.group(1)

        return {
            **single_fields,
            **multi_fields,
            "srx_ids": srx_ids,
            "biosample": biosample,
        }

    @staticmethod
    def _parse_gse_soft(text: str) -> Dict:
        """Parse GEO SOFT text for a GSE series → dict of metadata fields."""
        single_fields = {k: v for k, v in DEFAULT_GSE_SCHEMA["single_fields"].items()}
        multi_fields = {k: list(v) for k, v in DEFAULT_GSE_SCHEMA["multi_fields"].items()}
        key_map = DEFAULT_GSE_SCHEMA["key_map"]

        for line in text.splitlines():
            if not line.startswith("!") or "=" not in line:
                continue
            raw_key, _, value = line[1:].partition("=")
            key = raw_key.strip()
            value = value.strip()
            # GEO suffixes repeatable keys (e.g. Series_supplementary_file_1);
            # fall back to the unsuffixed key for the key_map lookup.
            if key not in key_map:
                key = re.sub(r"_\d+$", "", key)
            if key not in key_map:
                continue
            kind, field = key_map[key]
            if kind == "single":
                single_fields[field] = value
            else:
                multi_fields[field].append(value)

        return {**single_fields, **multi_fields}

    def get_gsm_pubmed_to_mapping(self, gsm_ids: list[str], pubmed_ids: list[int]) -> list[str]:
        """Return input IDs not yet covered in query_df.

        Scans query_df and filters out gsm_ids, gse_ids, and pubmed_ids that
        already appear in the respective columns. Returns the remaining new IDs
        as a flat list of strings (pubmed_ids are cast to str).
        """
        if self.query_df.empty:
            return list(gsm_ids), list(pubmed_ids)

        existing_gsms  = set(self.query_df["gsm_id"].dropna().unique())
        existing_pmids = set(self.query_df["pubmed_id"].dropna().unique())

        new_gsms = [g for g in gsm_ids   if g not in existing_gsms]
        new_pmids = [str(p) for p in pubmed_ids if p not in existing_pmids]
        return new_gsms, new_pmids

    def get_mapping_df(self, id_df: pd.DataFrame|None = None, pubmed_id_col: str = "pubmed_id", geo_id_col: str = "gsm_id") -> pd.DataFrame:
        """Return a DataFrame with columns pubmed_id, gse_id, gsm_id, original_gse_id.

        If id_df is provided, copy extra columns from id_df into mapping_df by
        matching each mapping row against id_df rows.  Match strategy (in order):
          1. geo_id_col (may be gsm_id or gse_id) — matched against the corresponding
             column in mapping_df (gsm_id or gse_id)
          2. pubmed_id_col — mapping_df.pubmed_id contains the value (handles
             comma-joined multi-pubmed strings)
        All columns in id_df except pubmed_id_col and geo_id_col are copied over.

        original_gse_id: always same as gse_id at Step 1. Will be used by Step 2 to track
        superseries when gse_id is replaced by subseries.
        """
        rows = []
        for gse_id, info in self.cache_gse.items():
            pubmed_ids = info.get("pubmed_ids") or []
            pubmed_ids_str = ", ".join(pubmed_ids)

            sample_ids = info.get("sample_ids") or []

            if sample_ids:
                for gsm in sample_ids:
                    rows.append({
                        "pubmed_id": pubmed_ids_str,
                        "gse_id": gse_id,
                        "gsm_id": gsm,
                        "original_gse_id": gse_id  # Step 1: original = current gse
                    })
            else:
                rows.append({
                    "pubmed_id": pubmed_ids_str if pubmed_ids_str else None,
                    "gse_id": gse_id,
                    "gsm_id": None,
                    "original_gse_id": gse_id  # Step 1: original = current gse
                })

        mapping_df = pd.DataFrame(rows, columns=["pubmed_id", "gse_id", "gsm_id", "original_gse_id"])

        if id_df is None or id_df.empty:
            return mapping_df

        extra_cols = [c for c in id_df.columns if c not in (pubmed_id_col, geo_id_col)]
        if not extra_cols:
            return mapping_df

        # geo_id_col may be "gsm_id" or "gse_id"; determine which mapping_df column to match
        mapping_geo_col = geo_id_col if geo_id_col in ("gsm_id", "gse_id") else "gsm_id"

        # Build lookup: geo value → extra cols dict (first match wins)
        geo_lookup: dict[str, dict] = {}
        for _, row in id_df.iterrows():
            geo_val = str(row[geo_id_col]).strip() if pd.notna(row[geo_id_col]) else ""
            if geo_val and geo_val not in geo_lookup:
                geo_lookup[geo_val] = {c: row[c] for c in extra_cols}

        # Build lookup: pubmed_id → extra cols dict (first match wins)
        pubmed_lookup: dict[str, dict] = {}
        for _, row in id_df.iterrows():
            pmid = str(row[pubmed_id_col]).strip() if pd.notna(row[pubmed_id_col]) else ""
            if pmid and pmid not in pubmed_lookup:
                pubmed_lookup[pmid] = {c: row[c] for c in extra_cols}

        def _match_row(map_row: pd.Series) -> dict:
            geo_val = str(map_row[mapping_geo_col]).strip() if pd.notna(map_row[mapping_geo_col]) else ""
            if geo_val and geo_val in geo_lookup:
                return geo_lookup[geo_val]

            pmid_str = str(map_row["pubmed_id"]) if pd.notna(map_row["pubmed_id"]) else ""
            for pmid in [p.strip() for p in pmid_str.split(",") if p.strip()]:
                if pmid in pubmed_lookup:
                    return pubmed_lookup[pmid]

            return {c: None for c in extra_cols}

        extra_data = mapping_df.apply(_match_row, axis=1, result_type="expand")
        mapping_df = pd.concat([mapping_df, extra_data], axis=1)
        return mapping_df

    def return_gsm_ids(self) -> dict[str, list[str]]:
        """Return a dict mapping each GSE ID to its list of GSM IDs."""
        result = {}
        for gse_id, gse_data in self.cache_gse.items():
            result[gse_id] = gse_data.get("sample_ids") or []
        return result

    def return_pubmed_ids(self) -> dict[str, list[str]]:
        """Return a dict mapping each GSE ID to its list of PubMed IDs."""
        result = {}
        for gse_id, gse_data in self.cache_gse.items():
            result[gse_id] = gse_data.get("pubmed_ids") or []
        return result



    
if __name__ == "__main__":
    cache_path = Path(__file__).parent.parent / "test" / "gse_cache.json"

    solver = GEO_Solver(
        gse_cache_path=cache_path,
    )

    print("=== query_df loaded from cache ===")
    print(solver.query_df.to_string())
    print(f"\n{solver.query_df['gse_id'].nunique()} GSEs, {len(solver.query_df)} rows")

    # test get_gsm_pubmed_to_mapping: these IDs are all in the cache
    already_known_gsms   = ["GSM2758471", "GSM5788492"]
    already_known_pmids  = ["30041684", "38099574"]
    new_gsm   = "GSM9999999"
    new_pmid  = "99999999"

    new_gsms, new_pmids = solver.get_gsm_pubmed_to_mapping(
        gsm_ids=already_known_gsms + [new_gsm],
        pubmed_ids=already_known_pmids + [new_pmid],
    )
    print("\n=== get_gsm_pubmed_to_mapping ===")
    print("new gsm_ids  (should be only GSM9999999):", new_gsms)
    print("new pubmed_ids (should be only 99999999):", new_pmids)

    print("\n=== mapping_df ===")
    print(solver.get_mapping_df().to_string())
