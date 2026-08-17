import json
import logging
import time
import pandas as pd
from pathlib import Path
from Bio import Entrez

try:
    from ..settings import NCBI_API_KEY, NCBI_EMAIL
except (ImportError, ValueError):
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from settings import NCBI_API_KEY, NCBI_EMAIL


DEFAULT_SCHEMA: list[tuple[str, str]] = [
    ("PMID",                                 "pmid"),
    ("Article.ArticleTitle",                 "title"),
    ("Article.Abstract.AbstractText",        "abstract"),
    ("Article.Journal.Title",                "journal"),
    ("Article.Journal.JournalIssue.PubDate", "year"),
    # ("Article.AuthorList",                   "authors"),
    ("MeshHeadingList",                      "mesh_terms"),
    ("KeywordList",                          "keywords"),
]


def _walk(node, path: list[str]):
    """Walk a dot-path through nested dicts, returning the value or ''."""
    if not path:
        return node
    key, rest = path[0], path[1:]
    if isinstance(node, dict):
        return _walk(node.get(key, ""), rest)
    return ""


class PubMed_Solver:
    """Query PubMed article metadata via Bio.Entrez for a list of PubMed IDs."""

    def __init__(
        self, pubmed_cache: Path = None,
        logger: logging.Logger = None,
    ):
        Entrez.email = NCBI_EMAIL
        Entrez.api_key = NCBI_API_KEY
        self.schema = DEFAULT_SCHEMA
        self.pubmed_cache = self.load_cache(pubmed_cache)
        self.logger = logger or logging.getLogger(__name__)

    def load_cache(self, cache_path: Path = None) -> dict:
        """Load PubMed cache from file."""
        if cache_path is None:
            return {}
        with open(cache_path, "r") as f:
            return json.load(f)

    def fetch(self, pubmed_ids: list, max_retries: int = 3) -> dict:
        query_ids: list[str] = []
        seen: set[str] = set()
        for pid in pubmed_ids:
            pid_str = str(pid).strip()
            if not pid_str or pid_str in seen or pid_str in self.pubmed_cache:
                continue
            seen.add(pid_str)
            query_ids.append(pid_str)

        return self._fetch_ids(query_ids, max_retries=max_retries)

    def _fetch_ids(self, query_ids: list[str], max_retries: int = 3) -> dict:
        if not query_ids:
            return {}

        records: dict = {}

        for attempt in range(max_retries):
            try:
                handle = Entrez.efetch(
                    db="pubmed", id=",".join(query_ids), rettype="xml", retmode="xml"
                )
                try:
                    raw = Entrez.read(handle)
                finally:
                    handle.close()

                for rec in raw["PubmedArticle"]:
                    medline = rec["MedlineCitation"]
                    pmid = str(medline["PMID"])
                    records[pmid] = self._extract(medline)
                    self.logger.debug(f"PMID {pmid}: fetched")
                return records

            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2 ** attempt
                    self.logger.warning(
                        f"fetch failed for {len(query_ids)} PMID(s) (attempt {attempt + 1}/{max_retries}): "
                        f"{e}, retrying in {wait_time}s"
                    )
                    time.sleep(wait_time)
                else:
                    self.logger.error(f"fetch failed for PMID batch {query_ids}: {e}")

        if len(query_ids) == 1:
            return {}

        mid = len(query_ids) // 2
        left = self._fetch_ids(query_ids[:mid], max_retries=max_retries)
        right = self._fetch_ids(query_ids[mid:], max_retries=max_retries)
        left.update(right)
        return left

    def _extract(self, medline: dict) -> dict:
        out = {}
        for src_path, dest_key in self.schema:
            raw_val = _walk(medline, src_path.split("."))
            out[dest_key] = self._process(src_path, raw_val)
        return out

    def _process(self, path: str, val):
        """Auto-detect processor based on path pattern."""
        if path == "Article.Abstract.AbstractText":
            return self._join_list(val)
        elif path == "Article.AuthorList":
            return self._authors(val)
        elif path == "MeshHeadingList":
            return self._mesh(val)
        elif path == "KeywordList":
            return self._keywords(val)
        elif path == "Article.Journal.JournalIssue.PubDate":
            return self._year(val)
        else:
            return str(val) if val else ""

    @staticmethod
    def _join_list(val) -> str:
        if isinstance(val, list):
            return " ".join(str(v) for v in val)
        return str(val)

    @staticmethod
    def _authors(val) -> list[str]:
        if not isinstance(val, list):
            return []
        return [f"{a.get('LastName', '')} {a.get('ForeName', '')}".strip() for a in val]

    @staticmethod
    def _mesh(val) -> list[str]:
        if not isinstance(val, list):
            return []
        return [str(h["DescriptorName"]) for h in val]

    @staticmethod
    def _keywords(val) -> list[str]:
        if not isinstance(val, list):
            return []
        # KeywordList is list of lists, flatten it
        keywords = []
        for kw_group in val:
            if isinstance(kw_group, list):
                keywords.extend(str(k) for k in kw_group)
            else:
                keywords.append(str(kw_group))
        return keywords

    @staticmethod
    def _year(val) -> str:
        if isinstance(val, dict):
            return str(val.get("Year", val.get("MedlineDate", "")))
        return str(val)
        

if __name__ == "__main__":
    def main():
        tsv_path = Path(__file__).parent.parent / "test" / "test_ids.tsv"
        df = pd.read_csv(tsv_path, sep="\t")
        top3 = df["pubmed_id"].dropna().astype(int).unique()[:3].tolist()
        print("Top 3 PubMed IDs:", top3)

        solver = PubMed_Solver()
        records = solver.fetch(top3)
        for pmid, info in records.items():
            print(f"\n[{pmid}] {info['title']}")
            print(f"  Journal : {info['journal']} ({info['year']})")
            # print(f"  Authors : {', '.join(info['authors'][:3])}")
            print(f"  Keywords: {', '.join(info['keywords'][:5])}")
            print(f"  Mesh    : {', '.join(info['mesh_terms'][:5])}")
            print(f"  Abstract: {info['abstract'][:200]}...")

    main()
