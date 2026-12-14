"""Evidence formatting and conservative deterministic location rules."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

GSM_FIELDS = ("title", "source_name", "characteristics", "description")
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


_LOCATION_PATTERNS = [
    (re.compile(r"\b(left|right|bilateral)\s+lung\s+(?:tumou?r|lesion|nodule)\b", re.I), "Lung"),
    (re.compile(r"\b(?:inguinal|axillary|iliac|mediastinal)\s+lymph\s+node\b", re.I), "lymph node"),
    (re.compile(r"\b(?:bone marrow|marrow)\b", re.I), "Bone marrow"),
    (re.compile(r"\b(?:peripheral blood|whole blood|cord blood)\b", re.I), "Peripheral blood"),
    (re.compile(r"\b(?:ascites|peritoneal fluid)\b", re.I), "Ascites"),
    (re.compile(r"\b(?:pleural fluid|pleural effusion)\b", re.I), "Pleural fluid"),
    (re.compile(r"\b(?:breast|lung|liver|colon|rectum|esophagus|skin|parotid gland|peritoneum|omentum)\b", re.I), None),
]


def deterministic_judge(metadata: dict[str, Any]) -> DeterministicResult:
    lines = evidence_lines(metadata)
    text = " ".join(x["text"] for x in lines)
    low = text.casefold()

    def source_id(fragment: str) -> str:
        return next((x["id"] for x in lines if fragment.casefold() in x["text"].casefold()), "gsm:unknown")

    loc_hits: list[tuple[str, str]] = []
    for pattern, value in _LOCATION_PATTERNS:
        for match in pattern.finditer(text):
            loc_hits.append((value or match.group(0), source_id(match.group(0))))
    # Deduplicate while preserving order.
    locations = list(dict.fromkeys(x[0] for x in loc_hits))
    location_ids = list(dict.fromkeys(x[1] for x in loc_hits))
    category_hits: list[tuple[str, str]] = []
    patterns = [
        (r"\b(?:blood|peripheral blood|whole blood|cord blood|pbmcs?|pbl)\b", "Blood"),
        (r"\b(?:bone marrow|marrow|bm)\b", "Bone marrow"),
        (r"\b(?:ascites|pleural fluid|pleural effusion)\b", "Ascites/Pleural fluid"),
        (r"\b(?:tumou?r tissue|tumou?r biopsy|fresh tumou?r|metastatic tumou?r|tumou?r cells?)\b", "Tumor"),
        (r"\b(?:cell line|organoid|in vitro|cultured cells?)\b", "Cell/tissue culture"),
    ]
    for raw, category in patterns:
        for match in re.finditer(raw, text, re.I):
            category_hits.append((category, source_id(match.group(0))))
    categories = list(dict.fromkeys(x[0] for x in category_hits))
    category_ids = list(dict.fromkeys(x[1] for x in category_hits))
    # Disease words can establish tumor material only when paired with tissue/material wording.
    if not categories and re.search(r"\b(?:melanoma|carcinoma|lymphoma|leukemia)\b", low) and re.search(r"\b(?:tissue|biopsy|fna|aspirate)\b", low):
        categories = ["Tumor"]
        category_ids = [x["id"] for x in lines]
    loc_conflict = len(locations) > 1 and not ({"Bone marrow", "Peripheral blood"} <= set(locations) and "PBMC" in text)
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
    )