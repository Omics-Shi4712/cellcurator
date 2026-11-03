"""Map cancer names and synonyms to Disease Ontology identifiers."""

from __future__ import annotations

import re
import unicodedata
import hashlib
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import networkx as nx


DEFAULT_OBO_PATH = Path(__file__).resolve().parent / "ref" / "doid.obo"
_UNKNOWN_VALUES = {"", "none", "null", "na", "n/a", "nan", "unknown"}
_SYNONYM_RE = re.compile(r'^"((?:\\.|[^"\\])*)"(?:\s|$)')
_DEFAULT_EMBEDDING_ENDPOINT = "https://api.openlux.ai/v1"
_DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
_EMBEDDING_BATCH_SIZE = 64
_EMBEDDING_TIMEOUT_SECONDS = 180
_EMBEDDING_MAX_RETRIES = 3
_CLINICAL_MODIFIERS = (
    "relapsed and refractory",
    "relapsed/refractory",
    "refractory or relapsed",
    "primary refractory",
    "recurrent",
    "relapsed",
    "refractory",
    "metastatic",
    "advanced",
)
_CANCER_ABBREVIATIONS = {
    "aml": "acute myeloid leukemia",
    "r aml": "acute myeloid leukemia",
    "r aml r aml": "acute myeloid leukemia",
    "mm": "multiple myeloma",
    "nsclc": "lung non small cell carcinoma",
}


@dataclass(frozen=True)
class DOIDResult:
    """One name-resolution result, including auditable candidate details."""

    input_name: str
    status: str
    doid: str = ""
    name: str = ""
    match_type: str = ""
    score: float | None = None
    margin: float | None = None
    model: str = ""
    core_name: str = ""
    candidates: tuple[dict[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["candidates"] = [dict(item) for item in self.candidates]
        return result


class DOIDResolver:
    """Resolve cancer names using a pinned DO OBO file and its ``is_a`` DAG.

    Candidate names are checked in precedence order: primary name, synonym,
    then alternate DOID identifier. Ambiguity is only resolved when exactly
    one candidate is a strict descendant of every other candidate.
    """

    CANCER_ROOT_ID = "DOID:162"

    def __init__(
        self,
        obo_path: str | Path | None = None,
        *,
        embedding_model: str = _DEFAULT_EMBEDDING_MODEL,
        embedding_api_key_env: str = "OPENAI_API_KEY_LLM",
        embedding_base_url: str | None = None,
        embedding_cache_path: str | Path | None = None,
        embedding_threshold: float = 0.55,
        embedding_margin: float = 0.0,
        auto_embed: bool = True,
    ) -> None:
        self.obo_path = Path(obo_path) if obo_path is not None else DEFAULT_OBO_PATH
        if not self.obo_path.is_file():
            raise FileNotFoundError(f"Disease Ontology OBO file not found: {self.obo_path}")
        try:
            import obonet
        except ImportError as exc:
            raise ImportError(
                "DOIDResolver requires 'obonet'. Install it with: pip install obonet networkx"
            ) from exc

        self.raw_graph = obonet.read_obo(str(self.obo_path))
        self.embedding_model = embedding_model
        self.embedding_api_key_env = embedding_api_key_env
        self.embedding_base_url = (embedding_base_url or os.environ.get("OPENAI_BASE_URL") or _DEFAULT_EMBEDDING_ENDPOINT).rstrip("/")
        self.embedding_cache_path = (
            Path(embedding_cache_path)
            if embedding_cache_path
            else self.obo_path.parent.parent / ".cache" / "doid_embeddings.json"
        )
        if not math.isfinite(embedding_threshold) or not 0 <= embedding_threshold <= 1:
            raise ValueError("embedding_threshold must be between 0 and 1")
        if not math.isfinite(embedding_margin) or not 0 <= embedding_margin <= 1:
            raise ValueError("embedding_margin must be between 0 and 1")
        self.embedding_threshold = embedding_threshold
        self.embedding_margin = embedding_margin
        self.auto_embed = auto_embed
        self.graph = nx.DiGraph()
        self.graph.add_nodes_from(self.raw_graph.nodes(data=True))
        for child, parent, key, data in self.raw_graph.edges(keys=True, data=True):
            if "is_a" in (str(key), str(data.get("relation", "")), str(data.get("typedef", ""))):
                self.graph.add_edge(child, parent)
        if not nx.is_directed_acyclic_graph(self.graph):
            raise ValueError("The Disease Ontology is_a graph must be a DAG.")
        if self.CANCER_ROOT_ID not in self.graph:
            raise ValueError(f"Cancer root {self.CANCER_ROOT_ID} is missing from {self.obo_path}")

        # Edges point child -> parent, so graph ancestors of the cancer root
        # are the cancer root and all of its ontology descendants.
        self.cancer_ids = nx.ancestors(self.graph, self.CANCER_ROOT_ID) | {self.CANCER_ROOT_ID}
        self._name_index: dict[str, set[str]] = defaultdict(set)
        self._synonym_index: dict[str, set[str]] = defaultdict(set)
        self._alt_id_index: dict[str, set[str]] = defaultdict(set)
        owner_by_label: dict[str, set[str]] = defaultdict(set)
        for doid, attrs in self.raw_graph.nodes(data=True):
            if doid not in self.cancer_ids:
                continue
            self._add(self._name_index, attrs.get("name", ""), doid)
            if attrs.get("name"):
                owner_by_label[str(attrs["name"])].add(doid)
            for synonym in attrs.get("synonym", []):
                value = self._synonym_value(str(synonym))
                self._add(self._synonym_index, value, doid)
                if value:
                    owner_by_label[value].add(doid)
            for alt_id in attrs.get("alt_id", []):
                self._add_id(self._alt_id_index, str(alt_id), doid)

        self.obsolete_names: dict[str, list[dict[str, str]]] = defaultdict(list)
        self.obsolete_ids: dict[str, list[dict[str, str]]] = defaultdict(list)
        self._candidate_texts = sorted(owner_by_label, key=str.casefold)
        self._candidate_owner_pairs = [
            (label, owner) for label in self._candidate_texts for owner in sorted(owner_by_label[label])
        ]
        self._load_obsolete_terms()

    @staticmethod
    def normalize_name(value: str) -> str:
        """Normalize case and punctuation while preserving Unicode letters."""
        text = unicodedata.normalize("NFKC", value).casefold().strip()
        text = "".join(" " if unicodedata.category(char)[0] in {"P", "S"} else char for char in text)
        return " ".join(text.split())

    @classmethod
    def _synonym_value(cls, raw: str) -> str:
        match = _SYNONYM_RE.match(raw)
        if not match:
            return raw
        # OBO uses backslash escaping inside quoted synonym text. Decode only
        # those escapes so non-ASCII labels remain intact.
        return re.sub(r"\\([\\\"])", r"\1", match.group(1))

    @classmethod
    def _add(cls, index: dict[str, set[str]], value: str, doid: str) -> None:
        key = cls.normalize_name(value)
        if key:
            index[key].add(doid)

    @staticmethod
    def _add_id(index: dict[str, set[str]], value: str, doid: str) -> None:
        index[value.strip().upper()].add(doid)

    def _load_obsolete_terms(self) -> None:
        """Read obsolete stanzas omitted by obonet to report them safely."""
        stanza: dict[str, list[str]] = defaultdict(list)

        def save() -> None:
            if "is_obsolete" not in stanza or "true" not in stanza["is_obsolete"]:
                return
            ids = stanza.get("id", [])
            if not ids:
                return
            record = {
                "doid": ids[0],
                "name": stanza.get("name", [ids[0]])[0],
                "replaced_by": stanza.get("replaced_by", [""])[0],
            }
            for raw_name in stanza.get("name", []):
                key = self.normalize_name(raw_name)
                if key:
                    self.obsolete_names[key].append(record)
            for raw_id in ids + stanza.get("alt_id", []):
                self.obsolete_ids[raw_id.strip().upper()].append(record)

        in_term = False
        with self.obo_path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.rstrip("\n")
                if line == "[Term]":
                    if in_term:
                        save()
                    stanza = defaultdict(list)
                    in_term = True
                elif line.startswith("["):
                    if in_term:
                        save()
                    stanza = defaultdict(list)
                    in_term = False
                elif in_term and ": " in line and not line.startswith("!"):
                    key, value = line.split(": ", 1)
                    stanza[key].append(value.strip())
        if in_term:
            save()

    def _candidate_records(self, ids: set[str], match_type: str) -> tuple[dict[str, str], ...]:
        return tuple(
            {"doid": doid, "name": str(self.raw_graph.nodes[doid].get("name", doid)), "match_type": match_type}
            for doid in sorted(ids)
        )

    def _resolve_candidates(self, original: str, ids: set[str], match_type: str) -> DOIDResult:
        if not ids:
            return DOIDResult(original, "unmatched")
        if len(ids) == 1:
            doid = next(iter(ids))
            return DOIDResult(original, "matched", doid, str(self.raw_graph.nodes[doid].get("name", doid)), match_type)

        winners = [candidate for candidate in ids if all(
            candidate == other or nx.has_path(self.graph, candidate, other)
            for other in ids
        )]
        records = self._candidate_records(ids, match_type)
        if len(winners) == 1:
            doid = winners[0]
            return DOIDResult(
                original,
                "hierarchy_resolved",
                doid,
                str(self.raw_graph.nodes[doid].get("name", doid)),
                match_type,
                records,
            )
        return DOIDResult(original, "ambiguous", candidates=records)

    def resolve_name(self, value: Any) -> DOIDResult:
        """Resolve a cancer name, returning an auditable status and candidates."""
        original = "" if value is None else str(value).strip()
        normalized = self.normalize_name(original)
        if normalized in _UNKNOWN_VALUES or normalized.startswith("unknown "):
            return DOIDResult(original, "unknown")

        # Allow direct active DOID or alt_id input in addition to names.
        id_key = original.upper()
        if id_key.startswith("DOID:"):
            if id_key in self.cancer_ids:
                return self._resolve_candidates(original, {id_key}, "doid")
            active_ids = self._alt_id_index.get(id_key, set())
            if active_ids:
                return self._resolve_candidates(original, active_ids, "alt_id")
            obsolete = self.obsolete_ids.get(id_key, [])
            if obsolete:
                return DOIDResult(original, "obsolete_review", candidates=tuple(obsolete))
            return DOIDResult(original, "unmatched")

        for index, match_type in ((self._name_index, "name"), (self._synonym_index, "synonym")):
            ids = index.get(normalized, set())
            if ids:
                return self._resolve_candidates(original, set(ids), match_type)

        obsolete = self.obsolete_names.get(normalized, [])
        if obsolete:
            replaceable = {item["replaced_by"] for item in obsolete if item.get("replaced_by") in self.cancer_ids}
            if len(replaceable) == 1 and len(replaceable) == len({item.get("replaced_by", "") for item in obsolete}):
                return self._resolve_candidates(original, replaceable, "obsolete_replaced_by")
            return DOIDResult(original, "obsolete_review", candidates=tuple(obsolete))
        if self.auto_embed:
            return self.resolve_many([original])[original]
        return DOIDResult(original, "unmatched")

    @staticmethod
    def _core_name_variants(value: str) -> list[str]:
        """Generate variants by removing disease extent/state modifiers only."""
        normalized = unicodedata.normalize("NFKC", value).strip()
        variants: list[str] = []

        def add(candidate: str) -> None:
            candidate = re.sub(r"\s+", " ", candidate).strip(" ,;:-")
            if candidate and candidate.casefold() != normalized.casefold() and candidate not in variants:
                variants.append(candidate)

        # Remove parenthetical abbreviations and leading mutation/fusion labels.
        add(re.sub(r"\s*\([^()]*\)\s*$", "", normalized))
        add(re.sub(r"^[A-Z0-9]+(?:[-/][A-Z0-9]+)*(?:-(?:ITD|mutated|positive|negative))?\s+", "", normalized))
        parenthetical = re.search(r"\(([^()]*)\)\s*$", normalized)
        if parenthetical:
            abbreviation = re.sub(r"[^A-Za-z0-9]+", " ", parenthetical.group(1)).strip().casefold()
            if abbreviation in _CANCER_ABBREVIATIONS:
                add(_CANCER_ABBREVIATIONS[abbreviation])

        for modifier in _CLINICAL_MODIFIERS:
            pattern = re.compile(rf"\b{re.escape(modifier)}\b", flags=re.IGNORECASE)
            if pattern.search(normalized):
                add(pattern.sub(" ", normalized))
        add(re.sub(r"\band\s+extramedullary\s+disease\b", "", normalized, flags=re.IGNORECASE))

        # Add a combined variant for stacked modifiers such as "advanced metastatic".
        combined = normalized
        for modifier in _CLINICAL_MODIFIERS:
            combined = re.sub(rf"\b{re.escape(modifier)}\b", " ", combined, flags=re.IGNORECASE)
        add(combined)
        for candidate in list(variants):
            normalized_candidate = DOIDResolver.normalize_name(candidate)
            abbreviation = _CANCER_ABBREVIATIONS.get(normalized_candidate)
            if abbreviation:
                add(abbreviation)
            # Conservative singular variants handle source pluralization while
            # still requiring an exact ontology name/synonym hit.
            if normalized_candidate.endswith("s") and not normalized_candidate.endswith("ss"):
                add(candidate[:-1])
        return variants

    def _resolve_core_exact(self, original: str) -> DOIDResult | None:
        for candidate in self._core_name_variants(original):
            result = self._resolve_exact(candidate)
            if result.doid and result.status in {"matched", "hierarchy_resolved"}:
                return DOIDResult(
                    original,
                    "core_name_matched",
                    result.doid,
                    result.name,
                    "core_name_" + result.match_type,
                    core_name=candidate,
                    candidates=result.candidates,
                )
        return None

    def resolve_many(self, values: list[Any]) -> dict[str, DOIDResult]:
        """Resolve a batch of names and embed unresolved names in one batch run."""
        direct: dict[str, DOIDResult] = {}
        unresolved: list[str] = []
        embedding_queries: dict[str, str] = {}
        for value in values:
            original = "" if value is None else str(value).strip()
            # Resolve deterministic ontology matches without triggering embedding.
            result = self._resolve_exact(original)
            direct[original] = result
            if result.status == "unmatched":
                core_result = self._resolve_core_exact(original)
                if core_result is not None:
                    direct[original] = core_result
                else:
                    unresolved.append(original)
                    variants = self._core_name_variants(original)
                    embedding_queries[original] = variants[-1] if variants else original
        if not unresolved or not self.auto_embed:
            return direct
        key = os.environ.get(self.embedding_api_key_env)
        if not key:
            for name in unresolved:
                direct[name] = DOIDResult(name, "embedding_unavailable")
            return direct
        queries = list(dict.fromkeys(embedding_queries.values()))
        texts = list(dict.fromkeys(self._candidate_texts + queries))
        vectors = self._embedding_vectors(texts, key)
        vector_for = dict(zip(texts, vectors))
        for name in unresolved:
            query = embedding_queries[name]
            embedded = self._score_embedding(name, vector_for[query], vector_for)
            direct[name] = DOIDResult(
                embedded.input_name,
                embedded.status,
                embedded.doid,
                embedded.name,
                "embedding_core" if embedded.doid else embedded.match_type,
                embedded.score,
                embedded.margin,
                embedded.model,
                query,
                embedded.candidates,
            )
        return direct

    def _resolve_exact(self, original: str) -> DOIDResult:
        normalized = self.normalize_name(original)
        if normalized in _UNKNOWN_VALUES or normalized.startswith("unknown "):
            return DOIDResult(original, "unknown")
        id_key = original.upper()
        if id_key.startswith("DOID:"):
            if id_key in self.cancer_ids:
                return self._resolve_candidates(original, {id_key}, "doid")
            active_ids = self._alt_id_index.get(id_key, set())
            if active_ids:
                return self._resolve_candidates(original, active_ids, "alt_id")
            obsolete = self.obsolete_ids.get(id_key, [])
            if obsolete:
                return DOIDResult(original, "obsolete_review", candidates=tuple(obsolete))
            return DOIDResult(original, "unmatched")
        for index, match_type in ((self._name_index, "name"), (self._synonym_index, "synonym")):
            ids = index.get(normalized, set())
            if ids:
                return self._resolve_candidates(original, set(ids), match_type)
        obsolete = self.obsolete_names.get(normalized, [])
        if obsolete:
            replaceable = {item["replaced_by"] for item in obsolete if item.get("replaced_by") in self.cancer_ids}
            if len(replaceable) == 1 and len(replaceable) == len({item.get("replaced_by", "") for item in obsolete}):
                return self._resolve_candidates(original, replaceable, "obsolete_replaced_by")
            return DOIDResult(original, "obsolete_review", candidates=tuple(obsolete))
        return DOIDResult(original, "unmatched")

    def _score_embedding(self, original: str, query: list[float], vector_for: dict[str, list[float]]) -> DOIDResult:
        scores: dict[str, float] = {}
        for label, doid in self._candidate_owner_pairs:
            scores[doid] = max(scores.get(doid, -1.0), self._cosine(query, vector_for[label]))
        ordered = sorted(scores, key=lambda doid: (-scores[doid], doid))
        if not ordered:
            return DOIDResult(original, "unmatched")
        top_score = scores[ordered[0]]
        tied = [doid for doid in ordered if abs(scores[doid] - top_score) <= 1e-12]
        if len(tied) > 1:
            # Match CASSIA's tie policy: prefer the shallower ontology term,
            # then use a stable hash of the input label.
            depths = {doid: self._term_depth(doid) for doid in tied}
            shallowest = min(depths.values())
            tied = [doid for doid in tied if depths[doid] == shallowest]
            digest = hashlib.sha256(self.normalize_name(original).encode("utf-8")).digest()
            winner = tied[int.from_bytes(digest[:8], "big") % len(tied)]
        else:
            winner = tied[0]
        second_score = max((scores[doid] for doid in ordered if doid not in tied), default=top_score)
        margin = top_score - second_score
        if top_score < self.embedding_threshold or margin < self.embedding_margin:
            return DOIDResult(
                original,
                "unmatched",
                match_type="embedding_below_threshold",
                score=top_score,
                margin=margin,
                model=self.embedding_model,
            )
        return DOIDResult(
            input_name=original,
            status="embedding_matched",
            doid=winner,
            name=str(self.raw_graph.nodes[winner].get("name", winner)),
            match_type="embedding",
            score=top_score,
            margin=margin,
            model=self.embedding_model,
            candidates=self._candidate_records({winner}, "embedding"),
        )

    def _term_depth(self, term_id: str) -> int:
        """Return minimum upward distance to a root, matching CASSIA tie policy."""
        memo: dict[str, int] = {}

        def depth(current: str, visiting: set[str]) -> int:
            if current in memo:
                return memo[current]
            if current in visiting:
                return 10**9
            parents = list(self.graph.successors(current))
            value = 0 if not parents else 1 + min(depth(parent, visiting | {current}) for parent in parents)
            memo[current] = value
            return value

        return depth(term_id, set())

    @staticmethod
    def _cosine(first: list[float], second: list[float]) -> float:
        first_norm = math.sqrt(sum(value * value for value in first))
        second_norm = math.sqrt(sum(value * value for value in second))
        if not first_norm or not second_norm or len(first) != len(second):
            return 0.0
        return sum(a * b for a, b in zip(first, second)) / (first_norm * second_norm)

    def _embedding_vectors(self, texts: list[str], key: str) -> list[list[float]]:
        cache: dict[str, list[list[float]]] = {}
        if self.embedding_cache_path.is_file():
            try:
                loaded = json.loads(self.embedding_cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cache = {str(k): v for k, v in loaded.items() if isinstance(v, list)}
            except (OSError, json.JSONDecodeError):
                cache = {}
        cache_keys = {
            text: f"{self.embedding_base_url}\t{self.embedding_model}\t{text}"
            for text in texts
        }
        # Reuse vectors generated by the earlier evaluator-compatible cache
        # format (model<TAB>text), then write them under the endpoint-aware key.
        legacy_keys = {text: f"{self.embedding_model}\t{text}" for text in texts}
        for text in texts:
            if cache_keys[text] not in cache and legacy_keys[text] in cache:
                cache[cache_keys[text]] = cache[legacy_keys[text]]
        missing = list(dict.fromkeys(text for text in texts if cache_keys[text] not in cache))
        for start in range(0, len(missing), _EMBEDDING_BATCH_SIZE):
            batch = missing[start:start + _EMBEDDING_BATCH_SIZE]
            payload = self._request_embeddings(batch, key)
            items = sorted(payload["data"], key=lambda item: item["index"])
            if len(items) != len(batch) or any("embedding" not in item for item in items):
                raise ValueError("embedding response does not align with request")
            for text, item in zip(batch, items):
                cache[cache_keys[text]] = item["embedding"]
            self.embedding_cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.embedding_cache_path.parent,
                prefix=self.embedding_cache_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as handle:
                json.dump(cache, handle)
                temporary = Path(handle.name)
            temporary.replace(self.embedding_cache_path)
        return [cache[cache_keys[text]] for text in texts]

    def _request_embeddings(self, batch: list[str], key: str) -> dict[str, Any]:
        body = json.dumps({"model": self.embedding_model, "input": batch, "encoding_format": "float"}).encode()
        request = urllib.request.Request(
            self.embedding_base_url + "/embeddings",
            data=body,
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
        for attempt in range(_EMBEDDING_MAX_RETRIES + 1):
            try:
                with urllib.request.urlopen(request, timeout=_EMBEDDING_TIMEOUT_SECONDS) as response:
                    payload = json.load(response)
                if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                    raise ValueError("embedding response lacks a data list")
                return payload
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or attempt >= _EMBEDDING_MAX_RETRIES:
                    raise RuntimeError(f"embedding request failed with HTTP {exc.code}") from exc
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                if attempt >= _EMBEDDING_MAX_RETRIES:
                    raise RuntimeError("embedding request failed after retries") from exc
            time.sleep(min(2 ** attempt, 30))
        raise RuntimeError("embedding request failed without a response")

    def resolve(self, value: Any) -> DOIDResult:
        """Compatibility alias for :meth:`resolve_name`."""
        return self.resolve_name(value)

