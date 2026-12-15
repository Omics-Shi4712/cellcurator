"""Evidence formatting and conservative deterministic location rules."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Keep field names visible in the evidence IDs.  The protocol fields are
# essential: source_name/characteristics often identify an organ, while the
# extraction or growth protocol identifies the material actually sequenced.
GSM_FIELDS = (
    "title", "source_name", "characteristics", "description",
    "extract_protocol", "growth_protocol", "growth_protocol_ch1",
    "supplementary_files",
)
GSE_FIELDS = ("title", "summary", "overall_design")


def _items(value: Any) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    return [str(x).strip() for x in values if str(x).strip()]


def evidence_lines(metadata: dict[str, Any], fields=GSM_FIELDS, prefix: str = "gsm") -> list[dict[str, str]]:
    result = []
    for field in fields:
        for index, value in enumerate(_items(metadata.get(field))):
            result.append({"id": f"{prefix}:{field}:{index}", "field": field, "text": value})
    return result


def evidence_text(metadata: dict[str, Any], fields=GSM_FIELDS, prefix: str = "gsm") -> str:
    return "\n".join(f"[{x['id']}] {x['field']}: {x['text']}" for x in evidence_lines(metadata, fields, prefix))


@dataclass
class DeterministicResult:
    location: str
    category: str
    location_status: str
    category_status: str
    location_ids: list[str]
    category_ids: list[str]
    candidates_location: list[str]
    candidates_category: list[str]
    reason: str
    conflict: str
    confidence: str
    tumor_material_status: str


_LOCATION_PATTERNS = [
    (re.compile(r"\b(left|right|bilateral)\s+lung\s+(?:tumou?r|lesion|nodule)\b", re.I), "Lung"),
    (re.compile(r"\b(?:inguinal|axillary|iliac|mediastinal)\s+lymph\s+node\b", re.I), "lymph node"),
    (re.compile(r"\blymph\s+node\b", re.I), "lymph node"),
    (re.compile(r"\b(?:bone marrow|marrow)\b", re.I), "Bone marrow"),
    (re.compile(r"\b(?:peripheral blood|whole blood|cord blood)\b", re.I), "Peripheral blood"),
    (re.compile(r"\b(?:ascites|peritoneal fluid)\b", re.I), "Ascites"),
    (re.compile(r"\b(?:pleural fluid|pleural effusion)\b", re.I), "Pleural fluid"),
    (re.compile(r"\b(?:breast|lung|liver|colon|rectum|esophagus|skin|chest wall|parotid gland|peritoneum|omentum)\b", re.I), None),
]


def deterministic_judge(metadata: dict[str, Any]) -> DeterministicResult:
    lines = evidence_lines(metadata)
    text = " ".join(x["text"] for x in lines)
    # Treat common separators as spaces for matching, while retaining the
    # original evidence text/IDs in the output.
    match_text = re.sub(r"[_-]+", " ", text)
    low = text.casefold()

    def source_id(fragment: str) -> str:
        needle = re.sub(r"[_-]+", " ", fragment).casefold()
        return next((x["id"] for x in lines if needle in re.sub(r"[_-]+", " ", x["text"]).casefold()), "gsm:unknown")

    loc_hits: list[tuple[str, str]] = []
    # Location should primarily come from sample-level descriptive fields.
    # A shared protocol may describe both blood and tumour branches and must not
    # override a sample's tissue label or create a false resolved location.
    location_lines = [x for x in lines if x["field"] in {"title", "source_name", "characteristics", "description"}]
    location_text = " ".join(x["text"] for x in location_lines)
    location_match_text = re.sub(r"[_-]+", " ", location_text)
    for pattern, value in _LOCATION_PATTERNS:
        for match in pattern.finditer(location_match_text):
            loc_hits.append((value or match.group(0), source_id(match.group(0))))
    # Deduplicate while preserving order.
    locations = list(dict.fromkeys(x[0] for x in loc_hits))
    location_ids = list(dict.fromkeys(x[1] for x in loc_hits))
    category_hits: list[tuple[str, str]] = []
    patterns = [
        (r"\b(?:blood|peripheral blood|whole blood|cord blood|pbmcs?|pbl)\b", "Blood"),
        (r"\b(?:bone marrow|marrow|bm)\b", "Bone marrow"),
        (r"\b(?:ascites|pleural fluid|pleural effusion)\b", "Ascites/Pleural fluid"),
        (r"\b(?:tumou?r tissue|tumou?r biopsy|fresh tumou?r|metastatic tumou?r|tumou?r cells?|tumou?r biopsy samples?)\b", "Tumor"),
        (r"\b(?:cell line|organoid|in vitro|cultured cells?)\b", "Cell/tissue culture"),
    ]
    for raw, category in patterns:
        for match in re.finditer(raw, match_text, re.I):
            category_hits.append((category, source_id(match.group(0))))
    categories = list(dict.fromkeys(x[0] for x in category_hits))
    category_ids = list(dict.fromkeys(x[1] for x in category_hits))
    sample_text = " ".join(x["text"] for x in lines if x["field"] in {"title", "source_name", "characteristics", "description"})
    # A shared extraction protocol may mention both PBMC isolation and tumour
    # biopsy processing.  If the current GSM identifies itself as a tissue
    # sample and the sample-level text does not identify blood, retain Tumor
    # rather than treating the shared protocol's PBMC branch as this sample.
    if "Tumor" in categories and "Blood" in categories:
        if re.search(r"\b(?:tissue|tumou?r|biopsy|lesion)\b", sample_text, re.I) and not re.search(r"\b(?:blood|pbmcs?|pbl)\b", sample_text, re.I):
            categories = ["Tumor"]
            category_ids = [x[1] for x in category_hits if x[0] == "Tumor"]
    # Protocol wording can establish the material even when source_name only
    # contains an organ or diagnosis.  Do not use cancer diagnosis alone.
    if not categories and re.search(r"\b(?:tumou?r\s+biops|fresh\s+tumou?r|metastatic\s+(?:tumou?r|lesion)|tumou?r\s+tissue|tumou?r\s+cells?)\b", low):
        categories = ["Tumor"]
        category_ids = [x["id"] for x in lines]
    tumor_material_status = "tumor" if "Tumor" in categories else (
        "unknown" if re.search(r"\b(?:tumou?r|biopsy|aspirate|lesion)\b", low) else "unknown"
    )
    # A sample-level tissue location plus protocol mentions of another branch
    # is not automatically a location conflict; protocol is category evidence.
    loc_conflict = len(locations) > 1
    cat_conflict = len(categories) > 1
    return DeterministicResult(
        location=locations[0] if len(locations) == 1 and not loc_conflict else "unknown: conflicting or insufficient anatomical evidence",
        category=categories[0] if len(categories) == 1 and not cat_conflict else ("unknown: conflicting material evidence" if cat_conflict else "unknown: material category not explicit"),
        location_status="conflicting" if loc_conflict else ("resolved" if len(locations) == 1 else "unknown"),
        category_status="conflicting" if cat_conflict else ("resolved" if len(categories) == 1 else "unknown"),
        location_ids=location_ids, category_ids=category_ids,
        candidates_location=locations, candidates_category=categories,
        reason="" if len(locations) == 1 else "no unique anatomical sampling site in GSM evidence",
        conflict="multiple incompatible anatomical candidates" if loc_conflict or cat_conflict else "",
        confidence="high" if len(locations) == 1 and len(categories) == 1 and not loc_conflict and not cat_conflict else "low",
        tumor_material_status=tumor_material_status,
    )