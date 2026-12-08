"""Core pipeline: evidence-based per-GSM cancer-type judgment + DOID mapping.

Design:
  L0  Read GSM evidence (title/source_name/characteristics/description) and the
      recorded cancer subtype. Run deterministic DOID resolution and negation
      detection on the GSM text.
  L1  If the deterministic resolver found a unique DOID AND the GSM evidence does
      not contradict it (no negation, no competing non-cancer lesion), accept.
  L2  Otherwise send the GSM to the LLM with its evidence + GSE context + the
      deterministic candidate DOIDs. The LLM judges cancer subtype (5-way) and
      returns a normalized diagnosis term. The deterministic layer MUST verify
      that term against the local ontology before producing a DOID.
  L3  Map the verified diagnosis term to DOID + disease class. Emit the output row.
"""
from __future__ import annotations

import csv
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    from .models import (
        CancerJudgmentBatch, CancerJudgmentRecord, OUTPUT_COLUMNS, VALID_CANCER_SUBTYPES,
    )
    from .ontology import (
        CancerDOIDResolver, DiseaseOntology, has_non_cancer_disease,
        is_negation_or_healthy, normalize_text,
        _extract_parenthetical, _split_separators, _strip_modifiers, _disease_nucleus,
    )
    from .prompts import cancer_judgment_prompt
except ImportError:
    from models import (  # type: ignore
        CancerJudgmentBatch, CancerJudgmentRecord, OUTPUT_COLUMNS, VALID_CANCER_SUBTYPES,
    )
    from ontology import (  # type: ignore
        CancerDOIDResolver, DiseaseOntology, has_non_cancer_disease,
        is_negation_or_healthy, normalize_text,
        _extract_parenthetical, _split_separators, _strip_modifiers, _disease_nucleus,
    )
    from prompts import cancer_judgment_prompt  # type: ignore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Evidence reading
# ---------------------------------------------------------------------------

GSM_EVIDENCE_FIELDS = ("title", "source_name", "characteristics", "description")
GSE_CONTEXT_FIELDS = ("title", "summary", "overall_design")


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " | ".join(str(v).strip() for v in value if v is not None and str(v).strip())
    return str(value).strip()


def gsm_evidence(metadata: dict[str, Any]) -> str:
    return " | ".join(
        f"{k}: {_to_text(metadata.get(k))}" for k in GSM_EVIDENCE_FIELDS
        if _to_text(metadata.get(k))
    )


def gse_context(metadata: dict[str, Any]) -> str:
    return " | ".join(
        f"{k}: {_to_text(metadata.get(k))}" for k in GSE_CONTEXT_FIELDS
        if _to_text(metadata.get(k))
    )


# ---------------------------------------------------------------------------
# Cancer subtype -> disease class mapping
# ---------------------------------------------------------------------------

SUBTYPE_TO_CLASS = {
    "Cancer": "1",
    "Neoplasm": "2",
    "Other disease": "3",
    "Healthy": "4",
    "Normal": "4",
}


def class_for_subtype(subtype: str, doid: str | None, ont: DiseaseOntology) -> str:
    """Derive Disease class from the cancer subtype label and DOID.

    The DOID ancestry is authoritative when present; the subtype label is the
    fallback for Healthy/Normal/unknown (which have no DOID).
    """
    if subtype.startswith("unknown"):
        return "5"
    if subtype in ("Healthy", "Normal"):
        return "4"
    if doid:
        return str(ont.disease_class(doid))
    # subtype is Cancer/Neoplasm/Other disease but no DOID resolved
    return SUBTYPE_TO_CLASS.get(subtype, "5")


# ---------------------------------------------------------------------------
# Per-GSM judgment record
# ---------------------------------------------------------------------------

@dataclass
class SampleJudgment:
    sample_id: str
    source_dataset: str
    original_gse: str
    dataset_id: str = ""
    recorded: str = ""
    cancer_subtype: str = ""
    recorded_verbatim: Optional[str] = None  # exact upstream string; written to output as-is
    attachment_subtype: str = ""
    attachment_source: str = ""
    attachment_status: str = ""  # accepted_disease | rejected_non_disease | no_match
    attachment_doid: str = ""
    attachment_doid_verified_name: str = ""
    attachment_disease_class: str = ""
    normalized_diagnosis: str = ""
    doid: str = ""
    doid_verified_name: str = ""   # canonical name from doid.obo for the mapped DOID
    disease_class: str = "5"
    resolve_tier: str = ""
    doid_confidence: str = "none"
    needs_llm: bool = False
    llm_record: Optional[CancerJudgmentRecord] = None


# ---------------------------------------------------------------------------
# Deterministic per-GSM evaluation
# ---------------------------------------------------------------------------

# Patient/treatment-timepoint signals in GSM title: the sample is evidently
# from a patient in a treatment study even though no diagnosis is stated.
# Used to decide whether to pass GSE context in the LLM call.
_PATIENT_TITLE = re.compile(
    r"\b(pre[-_]?tx|post[-_]?tx|pretreatment|posttreatment|pre[-_\s]treatment|"
    r"post[-_\s]treatment|baseline|on[-_]?treatment|treatment[-_\s]naive|"
    r"on[-_\s]therapy|pre[-_\s]therapy|post[-_\s]therapy|"
    r"responder|non[-_]?responder|partial[-_\s]responder|"
    r"resected|resection|surgical(?:ly\s+resected)?|post[-_]?op(?:erative)?|"
    r"chemotherapy|immunotherapy|radiotherapy|chemo[-_]naive|"
    r"newly[-_\s]diagnosed|at[-_\s]diagnosis)\b",
    re.I,
)

# Healthy/normal donor signals that must outrank any patient-title signal
_HEALTHY_TITLE_RE = re.compile(
    r"\bhealthy\b|\bnormal\s+(donor|control|reference|volunteer)\b|\bHD\b",
    re.I,
)

# cancer/malignancy markers in free text
CANCER_MARK = re.compile(
    r"\b(tumou?r|carcinoma|malignant|malignancy|neoplasm|leukemia|leukaemia|"
    r"lymphoma|myeloma|sarcoma|glioma|glioblastoma|melanoma|blastoma|"
    r"adenocarcinoma|cancer|carcinomatosis|myelodysplastic|myeloproliferative)\b",
    re.I,
)


# explicit normal-tissue wording that must outrank any lesion keyword
NORMAL_EXPLICIT = re.compile(
    r"\b(pathological\s+lesions?:\s*normal|normal\s+tissue|normal\s+sample|"
    r"normal\s+biopsy|normal\s+mucosa|adjacent\s+normal|"
    r"non-?tumou?r\s+involve\w*|paracancerous)\b",
    re.I,
)

# neoplasm-ish (non-malignant) lesion keywords
NEOPLASM_LESION = re.compile(
    r"\b(adenoma|polyp|in\s+situ|intraepithelial|dysplasia|metaplasia|"
    r"precancerous|benign|leiomyoma|meningioma|hyperplasia)\b",
    re.I,
)

# phrase-level non-cancer disease extraction from free text
NON_CANCER_DIAG_PHRASE = re.compile(
    r"\b(chronic\s+atrophic\s+gastritis|atrophic\s+gastritis|non-?atrophic\s+gastritis|"
    r"gastritis|intestinal\s+metaplasia|gastric\s+metaplasia|metaplasia|"
    r"cirrhosis|colitis|fibrosis|hepatitis|dysplasia|hyperplasia|"
    r"adenoma|polyp|leiomyoma|benign\s+\w+|inflammatory\s+bowel\s+disease)\b",
    re.I,
)

# ---------------------------------------------------------------------------
# Bare organ / site names -> the cancer term they denote
# ---------------------------------------------------------------------------
# When the recorded value is only an anatomical site ("Colon", "Liver") the
# upstream extraction faithfully preserved the source wording ("cancer type:
# Colon"). The organ alone is not a diagnosis, but combined with an explicit
# cancer context in the same GSM it denotes that organ's cancer.
ORGAN_TO_CANCER: dict[str, str] = {
    "colon": "colon cancer",
    "colorectal": "colorectal cancer",
    "rectum": "rectal cancer",
    "rectal": "rectal cancer",
    "liver": "liver cancer",
    "hepatocellular": "hepatocellular carcinoma",
    "pancreas": "pancreatic cancer",
    "pancreatic": "pancreatic cancer",
    "esophagus": "esophageal cancer",
    "esophageal": "esophageal cancer",
    "oesophagus": "esophageal cancer",
    "lung": "lung cancer",
    "breast": "breast cancer",
    "stomach": "stomach cancer",
    "gastric": "stomach cancer",
    "prostate": "prostate cancer",
    "bladder": "bladder cancer",
    "ovary": "ovarian cancer",
    "ovarian": "ovarian cancer",
    "kidney": "kidney cancer",
    "renal": "kidney cancer",
    "thyroid": "thyroid cancer",
    "cervix": "cervical cancer",
    "cervical": "cervical cancer",
    "uterus": "uterine cancer",
    "uterine": "uterine cancer",
    "endometrium": "endometrial cancer",
    "endometrial": "endometrial cancer",
    "skin": "skin cancer",
    "brain": "brain cancer",
    "bone": "bone cancer",
    "blood": "leukemia",
    "marrow": "leukemia",
}

# explicit cancer context that licenses reading a bare organ as its cancer
CANCER_CONTEXT = re.compile(
    r"(\bcancer\s+type\s*:|\btumou?r\s+type\s*:|\bdisease\s+state\s*:\s*[^,|\]]*cancer|"
    r"\b(cancer|tumou?r|carcinoma|malignan\w*)\s*(patient|subject|sample|tissue)\b|"
    r"\bpatient\s+with\s+(advanced\s+)?(cancer|tumou?r|carcinoma)\b|"
    r"\bdiagnosis\s*:\s*[^,|\]]*(cancer|carcinoma|tumou?r)|"
    r"\b(advanced|metastatic|malignant)\s+(cancer|tumou?r|carcinoma|neoplasm)\b)",
    re.I,
)

BARE_ORGAN = re.compile(
    r"^(" + "|".join(sorted(map(re.escape, ORGAN_TO_CANCER), key=len, reverse=True)) + r")$",
    re.I,
)

# recorded values sometimes keep the source key, e.g. "cancer type: Colon"
RECORDED_KEY_PREFIX = re.compile(
    r"^\s*(cancer|tumou?r|disease|malignancy)\s*(type|subtype|site|diagnosis)?\s*[:=]\s*",
    re.I,
)


def _bare_organ_of(text: str) -> Optional[str]:
    """Return the canonical organ key if ``text`` is a bare organ/site name.

    Accepts both ``"Colon"`` and the key-prefixed form ``"cancer type: Colon"``
    that upstream extraction sometimes preserves verbatim.
    """
    t = (text or "").strip().strip("\"'").strip()
    for _ in range(2):
        if BARE_ORGAN.match(t):
            return t.lower()
        stripped = RECORDED_KEY_PREFIX.sub("", t).strip().strip("\"'").strip()
        if stripped == t or not stripped:
            break
        t = stripped
    return t.lower() if BARE_ORGAN.match(t) else None


def _extract_non_cancer_diagnosis(recorded: str, gsm_text: str) -> str:
    """Pull the concrete disease name out of the recorded value or GSM text.

    Handles ``unknown: ... 'pathological lesions: Chronic atrophic gastritis'``
    by taking the value after the last colon inside the quotes.
    """
    m = re.search(r"'[^']*:\s*([^']+)'", recorded)
    if m:
        diag = m.group(1).strip().rstrip("'").strip()
        if diag:
            return diag
    # recorded may itself be a bare diagnosis, e.g. "Gastric Metaplasia (severe)"
    if recorded and not recorded.lower().startswith("unknown"):
        stripped = re.sub(r"\s*\([^()]*\)\s*$", "", recorded).strip()
        if stripped and not CANCER_MARK.search(stripped):
            return stripped
    m2 = NON_CANCER_DIAG_PHRASE.search(gsm_text)
    return m2.group(0).lower() if m2 else ""


def _apply_non_cancer_evidence(
    j: "SampleJudgment", recorded: str, gsm_text: str, resolver: "CancerDOIDResolver",
) -> bool:
    """Settle a sample as Normal / Neoplasm / Other disease from its evidence.

    Applied to both ``unknown:`` and unresolved non-cancer recorded values so that
    the same disease is judged the same way regardless of how step2 phrased it.

    Returns True when the judgment was settled deterministically.
    """
    # 1. explicit normal tissue outranks any lesion keyword
    if NORMAL_EXPLICIT.search(gsm_text) or NORMAL_EXPLICIT.search(recorded):
        j.cancer_subtype = "Normal"
        j.normalized_diagnosis = "normal tissue"
        j.disease_class = "4"
        j.resolve_tier = "det_normal"
        j.doid_confidence = "high"
        return True

    # 2. non-cancer disease / precancerous lesion, with no malignancy marker
    lesion_text = f"{recorded} {gsm_text}"
    if not has_non_cancer_disease(lesion_text):
        return False
    if CANCER_MARK.search(gsm_text) and not NEOPLASM_LESION.search(gsm_text):
        return False

    is_neoplasm = bool(NEOPLASM_LESION.search(lesion_text))
    j.cancer_subtype = "Neoplasm" if is_neoplasm else "Other disease"
    j.disease_class = "2" if is_neoplasm else "3"
    j.resolve_tier = "det_non_cancer_lesion"
    j.doid_confidence = "medium"

    diag = _extract_non_cancer_diagnosis(recorded, gsm_text)
    j.normalized_diagnosis = diag
    if diag:
        res_nc = resolver.resolve(diag, allow_non_cancer=True)
        if res_nc.doid:
            j.doid = res_nc.doid
            j.doid_verified_name = resolver.ont.terms.get(res_nc.doid, {}).get("name", "")
            j.normalized_diagnosis = res_nc.canonical_name or diag
            j.resolve_tier = f"det_non_cancer_lesion__{res_nc.tier}"
            j.doid_confidence = "high" if res_nc.tier == "non_cancer_exact" else "medium"
    return True


def deterministic_judge(
    sample_id: str,
    source_dataset: str,
    original_gse: str,
    recorded: str,
    gsm_text: str,
    resolver: CancerDOIDResolver,
) -> SampleJudgment:
    """Try to settle the sample deterministically; mark needs_llm otherwise."""
    j = SampleJudgment(
        sample_id=sample_id, source_dataset=source_dataset,
        original_gse=original_gse, recorded=recorded,
    )

    # recorded value already an unknown placeholder
    rec_lower = recorded.strip().lower()
    if rec_lower.startswith("unknown"):
        # --- check the recorded text itself for a health/status signal ----
        # e.g. "unknown: ...disease state is 'healthy'"
        RECORDED_HEALTHY = re.compile(
            r"disease\s+state\s+(?:is\s+)?['\"]?healthy['\"]?|"
            r"['\"]?healthy\s+(?:donor|control|individual|volunteer|subject)['\"]?|"
            r"healthy\s+individual|healthy\s+donor",
            re.I,
        )
        RECORDED_NORMAL = re.compile(
            r"disease\s+state\s+(?:is\s+)?['\"]?normal['\"]?|"
            r"['\"]?normal\s+(?:tissue|sample|control|donor)['\"]?|"
            r"pathological\s+lesions?\s*:\s*normal",
            re.I,
        )
        if RECORDED_HEALTHY.search(recorded) or re.search(
            r"\bhealthy\s+(donor|control|volunteer|individual|subject)\b", recorded, re.I
        ):
            j.cancer_subtype = "Healthy"
            j.normalized_diagnosis = "healthy"
            j.disease_class = "4"
            j.resolve_tier = "det_healthy_in_recorded"
            j.doid_confidence = "high"
            return j
        if RECORDED_NORMAL.search(recorded):
            j.cancer_subtype = "Normal"
            j.normalized_diagnosis = "normal tissue"
            j.disease_class = "4"
            j.resolve_tier = "det_normal_in_recorded"
            j.doid_confidence = "high"
            return j

        # healthy donor wording is more specific than "normal tissue"
        if re.search(r"\bhealthy\s+(donor|control|volunteer|subject)\b", gsm_text, re.I):
            j.cancer_subtype = "Healthy"
            j.normalized_diagnosis = "healthy"
            j.disease_class = "4"
            j.resolve_tier = "det_healthy"
            j.doid_confidence = "high"
            return j
        # Normal / Neoplasm / Other disease, shared with the non-unknown path
        if _apply_non_cancer_evidence(j, recorded, gsm_text, resolver):
            return j
        # GSM text carries an explicit cancer name
        if CANCER_MARK.search(gsm_text):
            j.needs_llm = True
            j.resolve_tier = "unknown_input_but_gsm_has_cancer_term"
            return j
        # Sample title has patient/treatment signals (PreTx, PostTx, baseline,
        # resected, etc.) but no healthy-donor signal → the sample is from a
        # patient whose disease is not stated in the GSM itself.  Route to LLM
        # with GSE context enabled so the study-level disease can fill the gap.
        _title_m = re.match(r"title:\s*([^|]+?)(?:\s*\||\s*$)", gsm_text)
        _gsm_title = _title_m.group(1).strip() if _title_m else ""
        if _PATIENT_TITLE.search(_gsm_title) and not _HEALTHY_TITLE_RE.search(_gsm_title):
            j.needs_llm = True
            j.resolve_tier = "title_patient_needs_gse_context"
            return j
        # nothing resolvable
        j.cancer_subtype = "unknown: no cancer, disease, or health status recorded for this sample"
        j.disease_class = "5"
        j.resolve_tier = "det_no_evidence"
        j.doid_confidence = "high"
        return j

    # recorded value is a real candidate — run DOID resolver
    res = resolver.resolve(recorded)

    # --- bare organ/site + explicit cancer context --------------------
    # The source may record only the anatomical site ("Colon", or the
    # key-prefixed form "cancer type: Colon"). The recorded field must stay
    # verbatim, but combined with an explicit cancer context in the same GSM
    # the organ denotes that organ's cancer.
    organ_key = _bare_organ_of(recorded)
    if organ_key and CANCER_CONTEXT.search(gsm_text):
        cancer_name = ORGAN_TO_CANCER[organ_key]
        organ_res = resolver.resolve(cancer_name)
        if organ_res.doid:
            j.cancer_subtype = "Cancer"
            j.doid = organ_res.doid
            j.doid_verified_name = resolver.ont.terms.get(organ_res.doid, {}).get("name", "")
            j.normalized_diagnosis = organ_res.canonical_name or cancer_name
            j.disease_class = str(resolver.ont.disease_class(organ_res.doid))
            j.resolve_tier = "organ_site_to_cancer"
            j.doid_confidence = "medium"
            return j
    # a bare organ with no cancer context is not a diagnosis
    if organ_key:
        j.cancer_subtype = (
            f"unknown: source records only the anatomical site '{recorded}' "
            f"with no cancer or disease diagnosis"
        )
        j.disease_class = "5"
        j.resolve_tier = "organ_site_no_context"
        j.doid_confidence = "high"
        return j

    if res.tier == "too_broad":
        # Deliberately unmapped: collapsing "solid tumor"/"cancer" into DOID:162
        # carries no discriminating information. Settle here rather than
        # spending an LLM call on a term the ontology cannot resolve further.
        j.cancer_subtype = (
            f"unknown: source records only the non-specific term '{recorded}'; "
            f"no specific cancer or disease type is given"
        )
        j.disease_class = "5"
        j.resolve_tier = "too_broad_term"
        j.doid_confidence = "high"
        # A bare "tumor"/"cancer" is not a final diagnosis. Let the later
        # GSM+GSE LLM stage use the study context to recover a concrete disease
        # when the study names one, instead of stopping at too_broad_term.
        j.needs_llm = True
        return j

    if res.tier == "healthy_negation":
        # recorded itself says non-cancer / healthy
        if re.search(r"\bhealthy\b", recorded, re.I):
            j.cancer_subtype = "Healthy"
            j.normalized_diagnosis = "healthy"
        else:
            j.cancer_subtype = "Normal"
            j.normalized_diagnosis = "normal tissue"
        j.disease_class = "4"
        j.resolve_tier = "det_negation"
        j.doid_confidence = "high"
        return j

    if res.doid:
        # cross-check against GSM evidence for contradictions
        gsm_neg = is_negation_or_healthy(gsm_text)
        gsm_lesion = has_non_cancer_disease(gsm_text) and not CANCER_MARK.search(gsm_text)
        if gsm_neg or gsm_lesion:
            # GSM evidence contradicts a cancer DOID -> needs LLM to adjudicate
            j.needs_llm = True
            j.resolve_tier = f"{res.tier}__gsm_contradiction"
            j.doid = res.doid
            j.normalized_diagnosis = res.canonical_name or ""
            j.doid_confidence = res.confidence
            return j
        # accept deterministic result
        cls = str(resolver.ont.disease_class(res.doid))
        j.cancer_subtype = "Cancer" if cls == "1" else ("Neoplasm" if cls == "2" else "Other disease")
        j.doid = res.doid
        j.normalized_diagnosis = res.canonical_name or ""
        j.doid_verified_name = resolver.ont.terms.get(res.doid, {}).get("name", "")
        j.disease_class = cls
        j.resolve_tier = res.tier
        j.doid_confidence = res.confidence
        return j

    # deterministic resolver could not map -> check non-cancer evidence before LLM
    if _apply_non_cancer_evidence(j, recorded, gsm_text, resolver):
        return j

    # still unresolved -> needs LLM
    j.needs_llm = True
    j.resolve_tier = f"det_unresolved:{res.tier}"
    return j


def apply_attachment_judgment(
    judgment: SampleJudgment,
    label: str,
    source: str,
    resolver: CancerDOIDResolver,
    gsm_text: str,
) -> SampleJudgment:
    """Validate a sample-matched paper label without changing the GSM+GSE result.

    Explicit normal/healthy GSM metadata remains authoritative: an attachment
    can describe the patient's tumour while the measured sample is matched
    normal tissue.  Otherwise the attachment value is resolved exactly like a
    GSM diagnosis and becomes the final diagnosis without an unnecessary LLM
    call.
    """
    judgment.attachment_subtype = label
    judgment.attachment_source = source
    judgment.attachment_status = "rejected_non_disease"
    if is_negation_or_healthy(gsm_text):
        return judgment
    label_clean = str(label or "").strip()
    # Generic tissue/status values from attachment screening are evidence of a
    # specimen state, not a concrete disease diagnosis. In particular, values
    # such as "yes", "tumor", "normal", "tissue", and "status" must never
    # overwrite the GSM+GSE result.
    generic = re.fullmatch(
        r"(?:yes|no|unknown|tumou?r|cancer|neoplasm|malignan(?:cy|t)?|"
        r"normal|healthy|tissue|tumou?r tissue|normal tissue|status|case|"
        r"control|adj(?:acent)?[ ._-]+normal|positive|negative|[01])",
        label_clean.casefold(),
    )
    if not label_clean or generic:
        return judgment
    # Explicit non-neoplastic disease names are valid disease-type evidence too;
    # allow the full ontology only after the local disease detector confirms the
    # value is not merely a tissue/status word.
    res = resolver.resolve(label, allow_non_cancer=has_non_cancer_disease(label_clean))
    if res.doid:
        cls = str(resolver.ont.disease_class(res.doid))
        judgment.attachment_status = "accepted_disease"
        judgment.attachment_doid = res.doid
        judgment.attachment_doid_verified_name = resolver.ont.terms.get(res.doid, {}).get("name", "")
        judgment.attachment_disease_class = cls
        judgment.needs_llm = False
    return judgment


# ---------------------------------------------------------------------------
# GSE single-cohort disease upgrade
# ---------------------------------------------------------------------------

# Signals that the GSE contains a healthy / normal control group.
# If any of these appear, the GSE is mixed and we must NOT infer a disease
# for a GSM that has no own evidence.
_GSE_MIXED_SIGNALS = re.compile(
    r"\bhealthy\s+(donor|control|volunteer|subject|individual|reference)\b|"
    r"\bnormal\s+(donor|control|volunteer|reference)\b|"
    r"\bhealthy\s+controls?\b|"
    r"\bnon-?cancer\s+controls?\b|"
    r"pbmc\s+of\s+\w+\s+normal\s+donors?\b|"
    r"\bdisease.free\s+(donor|control|individual)\b|"
    r"\bhealthy\s+adults?\b|"
    r"\bhealthy\s+(patient|sample|specimen)s?\b",
    re.I,
)

# A GSE that says "patients with X, including A, B, or C" enrols several
# diseases and never states which sample carries which. Assigning any single
# one to a diagnosis-free GSM would be a guess, so treat it as mixed.
# The enumeration must actually name >=2 diseases: "including MYC and IRF4"
# is a gene list, not a cohort description.
_DISEASE_TOKEN = re.compile(
    r"\b(carcinoma|adenocarcinoma|leukemia|leukaemia|lymphoma|myeloma|sarcoma|"
    r"glioma|glioblastoma|melanoma|blastoma|neoplasm|neoplasia|cancer|tumou?r|"
    r"malignan\w*|disease|disorder|syndrome|"
    r"aml|mds|mpn|bpdcn|cll|dlbcl|hnscc|nsclc|gbm|crc)\b",
    re.I,
)


def _has_multi_disease_enumeration(text: str) -> bool:
    """True when the text lists two or more distinct diseases as one cohort."""
    for m in re.finditer(r"\b(?:including|such\s+as|namely)\b([^.;]{0,260})", text, re.I):
        distinct: set[str] = set()
        for item in re.split(r",|\bor\b|\band\b", m.group(1)):
            toks = _DISEASE_TOKEN.findall(item)
            if toks:
                distinct.add(" ".join(t.lower() for t in toks))
        if len(distinct) >= 2:
            return True
    return False

_NUMBER_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    "thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|"
    "thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred"
)

# Signals that the samples are all from patients with a disease.
_GSE_PATIENT_COHORT = re.compile(
    # "10 AML patients", "two patients", "16 patients with ..."
    rf"\b(?:\d+|(?:{_NUMBER_WORDS}))\s+(?:\w+[\s/-]+){{0,4}}patients?\b|"
    # "patients with X", "a leukaemia patient", "cancer patients"
    r"\bpatients?\s+with\b|"
    r"\b(?:a|an)\s+(?:\w+[\s-]+){0,3}patient\b|"
    r"\b\w+\s+patients?\b|"
    r"\bdiagnosed\s+with\b|"
    r"\bcohort\s+of\s+patients?\b|"
    r"\ball\s+(?:the\s+)?patients?\b|"
    r"\bpatient\s+samples?\b|"
    r"\bpatient\s+specimens?\b",
    re.I,
)


# A GSE that only says "cancer", "solid tumor" or "cancer patients" names no
# disease we could inherit; upgrading would just move the guess one level up.
# The GSE text must name a specific disease for a diagnosis-free GSM to adopt it.
# The organ list is explicit on purpose: a generic `\w+ cancer` pattern would
# also match "from cancer" / "with cancer" in prose.
_ORGAN_SITE = (
    r"ovarian|ovary|breast|lung|colon|colorectal|rectal|rectum|gastric|stomach|"
    r"esophag\w*|oesophag\w*|pancrea\w*|liver|hepatocellular|hepatic|prostate|"
    r"bladder|kidney|renal|thyroid|cervical|cervix|endometri\w*|uterine|uterus|"
    r"brain|skin|bone|head\s+and\s+neck|oral|nasopharyn\w*|testicular|testis|"
    r"adrenal|pituitary|bile\s+duct|gallbladder|gastroesophageal|gastro[\s-]+esophageal"
)

_SPECIFIC_DISEASE = re.compile(
    rf"\b("
    rf"(?:{_ORGAN_SITE})[\s-]+(?:cancer|carcinoma|adenocarcinoma|tumou?r|neoplas\w*)|"
    r"acute\s+myeloid\s+leuk[ae]emia|acute\s+lymphoblastic|chronic\s+lymphocytic|"
    r"leuk[ae]mia|lymphoma|myeloma|sarcoma|glioma|glioblastoma|medulloblastoma|"
    r"melanoma|blastoma|mesothelioma|adenocarcinoma|carcinoma|"
    r"myelodysplastic|myeloproliferative|"
    r"aml|mds|mpn|bpdcn|cll|dlbcl|hnscc|nsclc|gbm|crc|sll"
    r")\b",
    re.I,
)


def _gse_names_specific_disease(text: str) -> bool:
    """True when the GSE text names a concrete disease, not just 'cancer'."""
    # A bare generic phrase must not satisfy the check on its own.
    generic_only = re.fullmatch(
        r"[\s,:;()-]*(?:metastatic\s+)?(?:solid\s+)?"
        r"(?:cancer|tumou?r|malignan\w*|neoplas\w*)(?:\s+(?:patients?|samples?))?[\s.]*",
        text, re.I,
    )
    if generic_only:
        return False
    return bool(_SPECIFIC_DISEASE.search(text))


def gse_is_single_cohort(gse_meta: dict) -> bool:
    """Return True if this GSE enrols only disease patients, no healthy controls.

    Conservative: returns False whenever a mixed-cohort signal is present, so we
    never wrongly assign a disease to a healthy/control sample or to one sample
    of a multi-disease cohort.

    "Mixed" means either an explicit healthy/normal control group, or a study
    that enumerates several diseases without mapping them to samples
    ("patients with relapsed myeloid disease, including AML, MDS, MPN, or BPDCN").

    The GSE must also name a specific disease. "16 patients with metastatic
    solid tumors" tells us everyone is a patient but not what disease to assign,
    so it does not qualify.
    """
    text_parts = []
    for field in ("title", "summary", "overall_design"):
        v = gse_meta.get(field, "")
        if isinstance(v, list):
            v = " ".join(str(x) for x in v if x)
        if v:
            text_parts.append(str(v))
    text = " ".join(text_parts)
    if not text.strip():
        return False
    if _GSE_MIXED_SIGNALS.search(text):
        return False
    if _has_multi_disease_enumeration(text):
        return False
    if not _gse_names_specific_disease(text):
        return False
    return bool(_GSE_PATIENT_COHORT.search(text))



def _candidate_doids_for(recorded: str, resolver: CancerDOIDResolver,
                         ont: DiseaseOntology, limit: int = 15) -> list[dict]:
    """Collect candidate DOID terms to show the LLM as hints."""
    cands: list[dict] = []
    seen_ids: set[str] = set()

    def add_term(doid: str):
        if doid in seen_ids or doid not in ont.terms:
            return
        seen_ids.add(doid)
        t = ont.terms[doid]
        cands.append({"doid": doid, "name": t["name"], "synonyms": t.get("synonyms", [])})

    # exact + parenthetical + split variants
    for v in _variants(recorded):
        for hit in ont.lookup(v):
            add_term(hit["DOID"])
    # modifier-stripped
    stripped = _strip_modifiers(recorded)
    for v in _variants(stripped):
        for hit in ont.lookup(v):
            add_term(hit["DOID"])
    nucleus = _disease_nucleus(stripped) or _disease_nucleus(recorded)
    if nucleus:
        for hit in ont.lookup(nucleus):
            add_term(hit["DOID"])
    return cands[:limit]


def _variants(raw: str) -> list[str]:
    out = [raw]
    out.extend(_extract_parenthetical(raw))
    out.extend(_split_separators(raw))
    return [v for i, v in enumerate(out) if v and v not in out[:i]]


def run_llm_judgments(
    pending: list[SampleJudgment],
    gsm_cache: dict[str, dict],
    gse_cache: dict[str, dict],
    resolver: CancerDOIDResolver,
    ont: DiseaseOntology,
    runner: Any,
    registry: Any,
    batch_size: int = 8,
) -> list[SampleJudgment]:
    """Run the LLM judgment task on pending samples in batches.

    runner/registry follow the cellcurator StructuredTaskRunner/TaskRegistry API.
    If runner is None, returns pending unchanged (dry-run / no-LLM mode).
    """
    if runner is None or not pending:
        return pending

    # group pending by (source_dataset, recorded) to share context and cut calls
    groups: dict[tuple[str, str], list[SampleJudgment]] = defaultdict(list)
    for j in pending:
        groups[(j.source_dataset, j.recorded)].append(j)

    task_spec = registry.get("cancer_judgment")
    results: list[SampleJudgment] = []

    for (gse_id, recorded), items in groups.items():
        # build batches of GSMs
        for start in range(0, len(items), batch_size):
            batch = items[start:start + batch_size]
            samples_ctx = []
            for j in batch:
                meta = gsm_cache.get(j.sample_id, {})
                gse_meta = gse_cache.get(gse_id, {})
                gsm_txt = gsm_evidence(meta)
                # GSE context policy:
                #  - non-unknown recorded: always include context
                #  - unknown recorded + cancer term in GSM: include context
                #  - unknown recorded + patient-title tier: include context
                #    (sample is evidently a patient; study disease fills the gap)
                #  - gse_single_cohort_upgrade: include context
                #    (GSE is a single-disease cohort with no healthy controls)
                #  - unknown recorded + no disease signal in GSM: suppress context
                #    (prevents polluting healthy/cell-line/unknown samples with
                #     the GSE's dominant cancer)
                is_unknown_recorded = j.recorded.strip().lower().startswith("unknown")
                has_cancer_in_gsm = bool(CANCER_MARK.search(gsm_txt))
                is_patient_title_tier = j.resolve_tier in (
                    "title_patient_needs_gse_context",
                    "gse_single_cohort_upgrade",
                )
                allow_gse = (
                    not is_unknown_recorded
                    or has_cancer_in_gsm
                    or is_patient_title_tier
                )
                ctx_gse = gse_context(gse_meta) if allow_gse else ""
                samples_ctx.append({
                    "sample_id": j.sample_id,
                    "gsm_metadata": gsm_txt,
                    "gse_context": ctx_gse,
                    "context_mode": "gse_allowed" if ctx_gse else "gsm_only",
                    "recorded_cancer_subtype": j.recorded,
                    "candidate_doid_terms": _candidate_doids_for(j.recorded, resolver, ont),
                })
            entity_id = f"{gse_id}__{start}"
            try:
                batch_result: CancerJudgmentBatch = runner.run(
                    task_spec,
                    {"samples": samples_ctx},
                    entity_id,
                    source_metadata={"gse": gse_id, "recorded": recorded, "samples": [j.sample_id for j in batch]},
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("LLM judgment failed for %s: %s", entity_id, exc)
                for j in batch:
                    j.cancer_subtype = f"unknown: LLM judgment failed: {type(exc).__name__}"
                    j.disease_class = "5"
                    j.resolve_tier = "llm_failed"
                    j.doid_confidence = "none"
                    results.append(j)
                continue

            by_id = {r.sample_id: r for r in batch_result.records}
            for j in batch:
                rec = by_id.get(j.sample_id)
                if rec is None:
                    j.cancer_subtype = "unknown: LLM did not return a record for this sample"
                    j.disease_class = "5"
                    j.resolve_tier = "llm_missing_record"
                    j.doid_confidence = "none"
                    results.append(j)
                    continue
                j.llm_record = rec
                j.cancer_subtype = rec.coerce_cancer_subtype()
                j.normalized_diagnosis = rec.normalized_diagnosis.strip()
                # verify the normalized diagnosis against the ontology
                # use the full resolver (not just exact lookup) to handle name variants
                if j.normalized_diagnosis and not j.cancer_subtype.startswith("unknown") \
                        and j.cancer_subtype in ("Cancer", "Neoplasm", "Other disease"):
                    res = resolver.resolve(j.normalized_diagnosis)
                    if res.doid:
                        j.doid = res.doid
                        j.normalized_diagnosis = res.canonical_name or j.normalized_diagnosis
                        j.doid_verified_name = resolver.ont.terms.get(res.doid, {}).get("name", "")
                        j.disease_class = str(ont.disease_class(res.doid))
                        j.resolve_tier = f"llm_{res.tier}"
                        j.doid_confidence = res.confidence
                    else:
                        # LLM gave a name we cannot map; keep the subtype label
                        # but leave DOID empty and mark it
                        j.disease_class = SUBTYPE_TO_CLASS.get(j.cancer_subtype, "5")
                        j.resolve_tier = "llm_unverified"
                        j.doid_confidence = "none"
                elif j.cancer_subtype in ("Healthy", "Normal"):
                    # A healthy/normal sample has no disease DOID. Any DOID
                    # written earlier by the deterministic layer (which resolved
                    # the recorded cancer name before the GSM evidence showed
                    # adjacent-normal/control tissue) must be cleared, or the
                    # row would claim "Normal" while pointing at a cancer DOID.
                    j.disease_class = "4"
                    j.doid = ""
                    j.doid_verified_name = ""
                    j.resolve_tier = "llm_healthy_normal"
                    j.doid_confidence = "high"
                else:
                    j.disease_class = "5"
                    j.doid = ""
                    j.doid_verified_name = ""
                    j.resolve_tier = "llm_unknown"
                    j.doid_confidence = "none"
                results.append(j)

    return results


# ---------------------------------------------------------------------------
# Final invariant enforcement
# ---------------------------------------------------------------------------

def enforce_invariants(judgments: list[SampleJudgment],
                       ont: DiseaseOntology) -> list[SampleJudgment]:
    """Repair cross-field contradictions before writing output.

    Invariants:
      1. ``Disease class`` 4/5 (normal/healthy/unknown) must not carry a DOID —
         a normal or unknown sample has no disease entity to point at.
      2. A non-empty DOID must agree with ``Disease class``: the class is derived
         from the DOID's ancestry, never asserted independently.
      3. ``Cancer``/``Neoplasm``/``Other disease`` must have a class in 1–3;
         ``Healthy``/``Normal`` must be 4; unknown must be 5.
      4. A non-empty ``Cancer subtype`` is mandatory (no blank cells).
    """
    fixed = 0
    for j in judgments:
        sub = (j.cancer_subtype or "").strip()

        # 4. never leave a blank verdict
        if not sub:
            j.cancer_subtype = "unknown: no verdict produced for this sample"
            sub = j.cancer_subtype

        is_unknown = sub.lower().startswith("unknown")
        is_normal = sub in ("Healthy", "Normal")

        # 1. normal/healthy/unknown must not point at a disease entity
        if (is_normal or is_unknown) and j.doid:
            j.doid = ""
            j.doid_verified_name = ""
            fixed += 1

        # 2. class follows the DOID's ancestry when a DOID is present
        if j.doid:
            derived = str(ont.disease_class(j.doid))
            if j.disease_class != derived:
                j.disease_class = derived
                fixed += 1
            j.doid_verified_name = ont.terms.get(j.doid, {}).get("name", "") or j.doid_verified_name
            # a DOID in 1–3 must not sit under a Normal/Healthy/unknown label
            if derived in ("1", "2", "3") and (is_normal or is_unknown):
                j.doid = ""
                j.doid_verified_name = ""
                fixed += 1
        else:
            # 3. without a DOID the class must agree with the label
            expected = "4" if is_normal else ("5" if is_unknown else None)
            if expected and j.disease_class != expected:
                j.disease_class = expected
                fixed += 1
            if expected is None and j.disease_class not in ("1", "2", "3"):
                # subtyped as disease but no class: fall back to the label
                j.disease_class = SUBTYPE_TO_CLASS.get(sub, "5")
                fixed += 1

    if fixed:
        logger.info("Invariant repair applied to %d field(s)", fixed)
    return judgments


# ---------------------------------------------------------------------------
# CSV output
# ---------------------------------------------------------------------------

def write_output_csv(judgments: list[SampleJudgment], path: Path) -> None:
    """Write the final table.

    Column semantics (option B):
      * "Cancer subtype"      — the specific, standardised disease name; this is
                                the term that "DOID of cancer subtype" maps to.
      * "Disease category"    — the 5-way coarse label (Cancer / Neoplasm /
                                Other disease / Healthy / Normal / unknown: ...).
      * "Disease class"       — 1–5, derived from the DOID's ancestry.

    Internally the coarse label is still stored in ``j.cancer_subtype`` and the
    specific name in ``j.normalized_diagnosis``; only the emitted names differ,
    so the audit/debug fields keep working unchanged.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for j in judgments:
            category = j.cancer_subtype
            specific = j.normalized_diagnosis.strip()
            # Healthy/Normal have no disease entity; keep their conventional word.
            if not specific and category in ("Healthy", "Normal"):
                specific = "healthy" if category == "Healthy" else "normal tissue"
            # The new final column must remain auditable even when no concrete
            # disease was established.  Keep the legacy Cancer subtype column
            # unchanged, but expose the unknown reason in Final cancer subtype.
            # ``Cancer subtype`` and its DOID are always the uncontaminated
            # GSM+GSE baseline. Only an attachment value that passed the strict
            # disease validation above may override the final view.
            final_specific = specific or (category if category.lower().startswith("unknown") else "")
            final_doid = j.doid
            final_doid_name = j.doid_verified_name
            final_class = j.disease_class
            if j.attachment_status == "accepted_disease" and j.attachment_doid:
                final_specific = j.attachment_doid_verified_name or j.attachment_subtype
                final_doid = j.attachment_doid
                final_doid_name = j.attachment_doid_verified_name
                final_class = j.attachment_disease_class
            writer.writerow({
                "Source dataset": j.source_dataset,
                "Sample ID": j.sample_id,
                "Original GSE ID": j.original_gse,
                "Dataset ID": j.dataset_id,
                "Cancer subtype recorded in the data source": (
                    j.recorded_verbatim if j.recorded_verbatim is not None else j.recorded
                ),
                "Cancer subtype from paper attachment": j.attachment_subtype,
                "Final cancer subtype": final_specific,
                "Cancer subtype": specific,
                "Disease category": category,
                "Disease class": j.disease_class,
                "DOID of cancer subtype": j.doid,
                "doid_verified_name": j.doid_verified_name,
                "DOID of final cancer subtype": final_doid,
                "final_doid_verified_name": final_doid_name,
                "Final disease class": final_class,
                "paper attachment evidence status": j.attachment_status,
                "resolve_tier": j.resolve_tier,
                "doid_confidence": j.doid_confidence,
            })


def write_summary(judgments: list[SampleJudgment], path: Path) -> None:
    """Write a small summary report alongside the CSV."""
    n = len(judgments)
    tier = Counter(j.resolve_tier.split("__")[0].split(":")[0] for j in judgments)
    category = Counter(
        j.cancer_subtype if not j.cancer_subtype.startswith("unknown") else "unknown:..."
        for j in judgments
    )
    specific = Counter(
        j.normalized_diagnosis.strip() or "(none)"
        for j in judgments
        if j.normalized_diagnosis.strip()
    )
    cls = Counter(j.disease_class for j in judgments)
    doid_filled = sum(1 for j in judgments if j.doid)

    lines = [
        f"# Cancer axis extraction summary",
        f"",
        f"Total samples: {n}",
        f"DOID filled: {doid_filled} ({doid_filled / n * 100:.1f}%)" if n else "DOID filled: 0",
        f"",
        f"## Resolve tier distribution",
    ]
    for k, v in tier.most_common():
        lines.append(f"  {k:40s} {v:6d}  {v / n * 100:5.1f}%")
    lines.append(f"\n## Disease class distribution")
    for k in sorted(cls):
        try:
            from models import DISEASE_CLASS_LABEL
        except ImportError:
            from .models import DISEASE_CLASS_LABEL
        lines.append(f"  class {k} ({DISEASE_CLASS_LABEL.get(k, '?')}): {cls[k]:6d}  {cls[k] / n * 100:5.1f}%")
    lines.append(f"\n## Disease category distribution (coarse label)")
    for k, v in category.most_common():
        lines.append(f"  {k:40s} {v:6d}")
    lines.append(f"\n## Cancer subtype distribution (specific name, top 40)")
    for k, v in specific.most_common(40):
        lines.append(f"  {v:6d}  {k}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
