"""Independent extraction of ``Cancer subtype recorded in the data source``.

This branch does not read step2's ``sample_info.csv``. The field is extracted
here, from the GSM's own metadata only, following cellcurator's rule:

    preserve the source diagnosis / pathology / clinical subtype for the
    represented sample; never infer it from the study title, abstract,
    indication or outside knowledge.

Guarantees
----------
* Evidence is limited to the GSM's ``title``, ``source_name``, ``characteristics``
  and ``description``. GSE title/summary/overall_design are never shown.
* A non-unknown value is accepted only if it is a verbatim substring of that
  evidence (case/whitespace-insensitive match, but the *original* spelling from
  the evidence is what gets written). Anything else becomes ``unknown: <reason>``.
* The LLM is not allowed to translate, expand abbreviations, correct spelling or
  merge fragments; the verbatim check enforces this mechanically.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

EVIDENCE_FIELDS = ("title", "source_name", "characteristics", "description")

# characteristic keys whose value is, by itself, a disease/diagnosis statement.
# Ordered by priority: an explicit diagnosis outranks a generic status string.
STRONG_KEYS = (
    "cancer type", "tumor type", "tumor_type", "tumour type", "type of tumor",
    "diagnosis", "patient diagnosis", "clinical diagnosis", "disease diagnosis",
    "histological subtype", "histological_subtype", "histologic type",
    "who classification",
    "disease", "disease state", "disease_state", "disease group",
    "condition", "sample condition",
    "subject status",
)

# Anatomical/processing descriptors are intentionally not direct diagnoses.
# Their values remain available to the later GSM+GSE judgment prompt, but a
# value such as ``tissue: tumor`` or ``pathology: carcinoma`` must not outrank
# (or substitute for) an explicitly labelled disease/cancer field.
WEAK_KEYS: tuple[str, ...] = ()

# a value that names a disease/health state rather than a bare tissue or cell
DISEASE_VALUE = re.compile(
    r"\b(cancer|carcinoma|tumou?r|malignan\w*|neoplas\w*|leukemia|leukaemia|"
    r"lymphoma|myeloma|sarcoma|glioma|glioblastoma|melanoma|blastoma|"
    r"adenocarcinoma|dysplasia|metaplasia|neoplasia|gastritis|cirrhosis|"
    r"colitis|hepatitis|fibrosis|adenoma|polyp|benign|healthy|"
    r"normal\s+(tissue|donor|control|sample|adjacent)|adjacent\s+normal|"
    r"paracancerous|non.?tumou?r)\b",
    re.I,
)
_NULL_VALUES = {"", "na", "n/a", "nan", "none", "null", "unknown", "not available",
                "not applicable", "-", "?"}
_KV = re.compile(r"^\s*([^:]{2,40}?)\s*:\s*(.+?)\s*$")


# ---------------------------------------------------------------------------
# evidence + verbatim verification
# ---------------------------------------------------------------------------

def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if v is not None and str(v).strip()]
    s = str(value).strip()
    return [s] if s else []


def evidence_lines(meta: dict[str, Any]) -> list[str]:
    """The GSM's own text, one source item per line, prefixed by its field."""
    lines: list[str] = []
    for field in EVIDENCE_FIELDS:
        for item in _as_list(meta.get(field)):
            lines.append(item if field == "characteristics" else f"{field}: {item}")
    return lines


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"\s+", " ", t).strip()


def is_verbatim(quote: str, meta: dict[str, Any]) -> bool:
    """True when ``quote`` occurs inside a single evidence item of this GSM."""
    q = _norm(quote)
    if not q:
        return False
    return any(q in _norm(line) for line in evidence_lines(meta))


def restore_original_spelling(quote: str, meta: dict[str, Any]) -> str:
    """Return the evidence's own spelling of ``quote``.

    The match is case/whitespace-insensitive, so the model's casing could differ
    from the source. Slice the original line instead of trusting the model.
    """
    q = _norm(quote)
    for line in evidence_lines(meta):
        nl = _norm(line)
        idx = nl.find(q)
        if idx < 0:
            continue
        # fast path: normalisation was the identity for this line
        if nl == line.casefold() and len(nl) == len(line):
            return line[idx: idx + len(q)]
        # otherwise find a whitespace-tolerant match in the raw line
        pattern = r"\s+".join(re.escape(tok) for tok in quote.split())
        m = re.search(pattern, line, re.I)
        if m:
            return m.group(0)
        return quote.strip()
    return quote.strip()


# ---------------------------------------------------------------------------
# deterministic key extraction
# ---------------------------------------------------------------------------

def deterministic_candidates(meta: dict[str, Any]) -> list[tuple[str, str]]:
    """(key, value) pairs that state a disease, in priority order.

    Only explicit disease/cancer keys are accepted. Tissue, pathology, tumor,
    cell type and similar descriptors are deliberately excluded; they can still
    be considered together with GSE context by the later judgment stage.
    """
    found: list[tuple[int, str, str]] = []
    for item in _as_list(meta.get("characteristics")):
        m = _KV.match(item)
        if not m:
            continue
        key, value = m.group(1).strip(), m.group(2).strip()
        if _norm(value) in _NULL_VALUES:
            continue
        kf = key.casefold()
        if kf in STRONG_KEYS:
            found.append((STRONG_KEYS.index(kf), key, value))
        elif kf in WEAK_KEYS and DISEASE_VALUE.search(value):
            # rank weak keys after every strong key
            found.append((len(STRONG_KEYS) + WEAK_KEYS.index(kf), key, value))
    found.sort(key=lambda x: x[0])
    return [(k, v) for _, k, v in found]


# ---------------------------------------------------------------------------
# LLM task
# ---------------------------------------------------------------------------

class _Json(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RecordedRecord(_Json):
    sample_id: str
    recorded: str = Field(default="")
    evidence_field: str = Field(default="")


class RecordedBatch(_Json):
    records: list[RecordedRecord]


SYSTEM_EN = (
    "You are a careful biomedical metadata curator. You copy text from GEO sample "
    "metadata exactly as written and never add information. Return valid JSON only."
)


def recorded_prompt(context: dict[str, Any]) -> str:
    samples = context["samples"]
    return f"""{SYSTEM_EN}

Task: for each sample, report "Cancer subtype recorded in the data source": the
cancer diagnosis, pathology type, clinical subtype, or explicit disease/health
state that THIS sample's own metadata states.

Evidence is limited to the sample's own metadata lines shown below. You are given
no study-level information on purpose. Do not infer anything from what a study
might be about, from a drug's indication, from a cell line's usual origin, or
from outside knowledge.

Rules:
1. "recorded" must be copied character for character from ONE metadata line:
   same spelling, same capitalisation, same abbreviations, same language.
   Do not translate, expand an abbreviation, fix a typo, reorder words, or join
   text from different lines. Copy only the value, e.g. from "cancer type: Colon"
   return "Colon"; from "disease state: Healthy" return "Healthy".
2. Include explicit non-cancer states when stated for this sample (for example
   "Healthy", "Normal PBMC T Cells", "adjacent normal", "gastritis"), because
   they are part of what the source records.
3. If several different statements apply, copy the one that most directly
   states the diagnosis or disease state of this sample.
4. A sample name, patient code or tissue alone is not a diagnosis. A bare organ
   or tissue name is not a diagnosis unless a line labels it as the cancer or
   disease type (e.g. "cancer type: Liver").
5. If the metadata states no diagnosis or disease/health state for this sample,
   return "unknown: <specific reason in English>". Never guess.
6. "evidence_field" names the line you copied from (title, source_name,
   characteristics, or description); use "" for unknown.

Output: {{"records":[{{"sample_id":"GSM...","recorded":"...","evidence_field":"..."}}]}}
Return exactly one record per input sample, in the same order, no extra samples.

Input samples:
{json.dumps(samples, ensure_ascii=False, indent=2)}
"""


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------

@dataclass
class RecordedResult:
    recorded: str            # verbatim text, or "unknown: <reason>"
    source: str              # det_key | llm | llm_rejected | unknown | no_llm | llm_failed
    note: str = ""


def _unknown(reason: str) -> str:
    return f"unknown: {reason}"


def _from_deterministic(meta: dict[str, Any], prefer_first: bool) -> Optional[RecordedResult]:
    cands = deterministic_candidates(meta)
    distinct = {_norm(v) for _, v in cands}
    if not cands:
        return None
    # several different disease statements -> let the LLM pick, unless LLM is off
    if len(distinct) > 1 and not prefer_first:
        return None
    key, value = cands[0]
    return RecordedResult(restore_original_spelling(value, meta), "det_key", f"key={key}")


def extract_recorded(
    gsm_ids: list[str],
    gsm_cache: dict[str, dict[str, Any]],
    runner: Any = None,
    registry: Any = None,
    batch_size: int = 10,
    workers: int = 4,
) -> dict[str, RecordedResult]:
    """Extract the recorded field for every GSM, independent of step2."""
    results: dict[str, RecordedResult] = {}
    pending: list[str] = []

    for gsm in gsm_ids:
        meta = gsm_cache.get(gsm, {})
        det = _from_deterministic(meta, prefer_first=runner is None)
        if det is not None:
            results[gsm] = det
        elif not evidence_lines(meta):
            results[gsm] = RecordedResult(_unknown("sample has no metadata"), "unknown")
        else:
            pending.append(gsm)

    logger.info("recorded: %d from characteristic keys, %d need LLM, %d no metadata",
                sum(1 for r in results.values() if r.source == "det_key"),
                len(pending),
                sum(1 for r in results.values() if r.source == "unknown"))

    if not pending:
        return results
    if runner is None:
        for gsm in pending:
            results[gsm] = RecordedResult(
                _unknown("recorded field not extracted because the LLM is disabled"),
                "no_llm")
        return results

    spec = registry.get("extract_recorded")
    batches = [pending[i:i + batch_size] for i in range(0, len(pending), batch_size)]

    def run_batch(idx_batch: tuple[int, list[str]]) -> dict[str, RecordedResult]:
        idx, batch = idx_batch
        ctx = [{"sample_id": g, "metadata_lines": evidence_lines(gsm_cache.get(g, {}))}
               for g in batch]
        entity_id = f"recorded__{idx:05d}"
        out: dict[str, RecordedResult] = {}
        try:
            res: RecordedBatch = runner.run(
                spec, {"samples": ctx}, entity_id,
                source_metadata={"samples": batch,
                                 "lines": [c["metadata_lines"] for c in ctx]},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("recorded extraction failed for %s: %s", entity_id, exc)
            for g in batch:
                out[g] = RecordedResult(
                    _unknown(f"recorded extraction failed ({type(exc).__name__})"),
                    "llm_failed")
            return out

        by_id = {r.sample_id: r for r in res.records}
        for g in batch:
            rec = by_id.get(g)
            meta = gsm_cache.get(g, {})
            if rec is None:
                out[g] = RecordedResult(_unknown("model returned no record"), "llm_failed")
                continue
            value = (rec.recorded or "").strip()
            if value.lower().startswith("unknown"):
                out[g] = RecordedResult(value, "unknown")
            elif is_verbatim(value, meta):
                out[g] = RecordedResult(restore_original_spelling(value, meta), "llm",
                                        rec.evidence_field)
            else:
                # the model produced text that is not in the source: reject it
                out[g] = RecordedResult(
                    _unknown("model output was not found verbatim in the sample metadata"),
                    "llm_rejected", note=value[:120])
        return out

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for part in pool.map(run_batch, list(enumerate(batches))):
            results.update(part)
    return results
