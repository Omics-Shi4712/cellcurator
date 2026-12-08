"""LLM prompts for per-GSM cancer-type judgment.

The model's job is narrow and evidence-based: read the GSM metadata (and
GSE-level context as background only) and judge whether THIS sample is
cancer-related, what disease it carries, and whether to map it to DOID.

The model NEVER writes a DOID. It returns a normalized diagnosis term that
the deterministic layer must verify against the local ontology.
"""
from __future__ import annotations

import json
from typing import Any

SYSTEM_EN = (
    "You are a biomedical metadata curator specializing in oncology and single-cell "
    "datasets. Judge each sample's cancer/disease status strictly from the supplied "
    "evidence. Do not use outside knowledge to invent a diagnosis that the evidence "
    "does not support. Return valid JSON only."
)


def _evidence_block(gsm_text: str, gse_text: str, recorded: str,
                     candidate_doids: list[dict]) -> dict[str, Any]:
    """Build the evidence context dict embedded in the prompt."""
    return {
        "recorded_cancer_subtype": recorded,
        "gsm_metadata": gsm_text,
        "gse_context": gse_text,
        "candidate_doid_terms": candidate_doids,
    }


def cancer_judgment_prompt(context: dict[str, Any]) -> str:
    """English prompt: judge one (or a small batch of) GSM for cancer type.

    context keys:
      - samples: list of {sample_id, gsm_metadata, gse_context,
                          recorded_cancer_subtype, candidate_doid_terms}
    """
    samples = context["samples"]
    return f"""{SYSTEM_EN}

Task: For each sample below, judge whether it is cancer-related and what disease
it represents. Judge EACH sample independently from its own GSM evidence; the
GSE context is background only and must NOT override a sample's own evidence.
A sample whose GSM evidence describes normal, healthy, adjacent, non-tumor,
benign, or a non-cancer lesion (gastritis, metaplasia, dysplasia, adenoma,
polyp, cirrhosis, colitis, inflammation) is NOT a cancer sample even if the
GSE or study title mentions cancer — those study-level mentions describe other
samples in the cohort, not this one.

CRITICAL RULE — UNKNOWN RECORDED VALUES: When recorded_cancer_subtype starts
with "unknown:", it means the upstream extraction step could NOT identify a
cancer subtype from the source metadata. What you may use then depends on
this sample's "context_mode":

  * "gsm_only" — Judge ONLY from the GSM metadata text.
    - You MUST NOT infer a diagnosis from the GSE context, study title, or the
      fact that the study involves a certain cancer type.
    - If the GSM metadata itself does NOT name a specific cancer, disease, or
      health state, output cancer_subtype "unknown: <reason>" and
      normalized_diagnosis "".
    - A GSE about breast cancer does NOT mean every sample with unknown: is a
      breast cancer sample — control samples, healthy donors, adjacent normal
      tissue, and cell lines all appear in cancer GSEs.
    - Cell line names (MDA-MB-231, HeLa, etc.) are NOT sufficient to infer a
      cancer subtype unless the GSM characteristics explicitly state a diagnosis.

  * "gse_allowed" — The GSM names no disease, but the study design justifies
    inheriting it: this sample is a patient/treatment-timepoint sample
    ("PreTx", "PostTx", "baseline", "on-treatment", "resected", "newly
    diagnosed", "responder", "chemotherapy", "immunotherapy"), OR the GSE
    enrols only patients of a single disease and has no healthy control group.
    You MAY then use gse_context to identify the disease TYPE:
    - Use the most specific disease the GSE title/summary/overall_design names.
    - Fill in the disease TYPE only; do not invent a subtype the GSE never
      states.
    - If the GSE still names no concrete disease (only "cancer", "solid tumor",
     or no disease at all), or lists several diseases without saying which one
     this sample has, output "unknown: <reason>".

CRITICAL RULE — GENERIC TUMOR/CANCER VALUES: A recorded value such as
"tumor", "tumour", "cancer", "neoplasm", "malignancy", or "solid tumor"
is only a broad status and is NOT a specific diagnosis. Do not return the same
generic word as normalized_diagnosis. Use GSM+GSE evidence to identify a
concrete disease when the study context supports one. If no concrete disease
is supported, return "unknown: <reason>" with normalized_diagnosis "".
    - A healthy-donor signal in the GSM ALWAYS wins: never label a
      "healthy donor" / "normal control" sample as cancer, whatever the GSE says.

CRITICAL RULE — ADJACENT NORMAL / PAIRED CONTROL SAMPLES: When the GSM
metadata says "adjacent normal", "adjacent non-tumor", "normal tissue",
"matched normal", "paracancerous", "disease-free", or "healthy control",
the cancer_subtype MUST be Normal or Healthy — NOT Cancer — even if the
recorded_cancer_subtype names a cancer type. These samples are controls
collected from cancer patients, not cancer samples themselves.

CRITICAL RULE — PATIENT SAMPLES WITHOUT AN IN-SAMPLE DIAGNOSIS: When the
GSM metadata does not name a disease, but the sample title or
characteristics clearly mark it as a patient or treatment-timepoint sample
("PreTx", "PostTx", "baseline", "on-treatment", "resected", "newly
diagnosed", "responder", "chemotherapy", "immunotherapy", etc.) AND it is
NOT labelled "healthy donor" / "healthy control" / "normal donor", then
this sample is from a disease patient in the study. In this case you MAY
use the GSE context to identify the disease type, because the study
enrolled only that disease's patients. Apply it narrowly:
  * Use GSE context to fill the disease TYPE only (e.g. "glioma",
    "breast cancer"), not to invent a specific subtype the GSM never states.
  * Prefer the most specific disease the GSE overall_design/summary names.
  * If the GSE context itself names no single dominant disease, or the GSE
    has a mixed cohort (disease + healthy controls) and this sample's
    title does not distinguish it, output "unknown: <reason>".
  * A healthy-donor title ALWAYS wins: never label a "healthy donor"
    sample as cancer, regardless of the GSE.

For each sample return:
- "sample_id": the input GSM ID, verbatim.
- "cancer_subtype": one of Cancer, Neoplasm, Other disease, Healthy, Normal,
  or "unknown: <specific reason>". Use:
    * Cancer  — GSM evidence supports a malignant diagnosis (carcinoma, leukemia,
      lymphoma, myeloma, sarcoma, glioma, melanoma, or an explicit cancer name).
    * Neoplasm — GSM evidence supports a tumor/benign/in-situ/precancerous lesion
      (benign tumor, adenoma, polyp, carcinoma in situ, intraepithelial neoplasia,
      metaplasia, dysplasia) but NOT a malignant cancer.
    * Other disease — GSM evidence supports a non-tumor disease (gastritis,
      cirrhosis, colitis, hepatitis, fibrosis, inflammation, autoimmune disease).
    * Healthy — GSM evidence explicitly says healthy donor / healthy control.
    * Normal — GSM evidence explicitly says normal tissue, adjacent non-tumor,
      paracancerous, or matched normal control.
    * "unknown: <reason>" — the evidence records no cancer, disease, or health
      status for this sample. Give the specific reason in English.
- "normalized_diagnosis": the most specific standard disease name in English that
  the GSM evidence supports, lowercase except for proper nouns and gene names
  (e.g. "acute myeloid leukemia", "triple-negative breast cancer",
  "high-grade serous ovarian cancer", "diffuse large B-cell lymphoma").
  For Healthy/Normal use "healthy" or "normal tissue".
  For unknown, use an empty string "".
  Expand abbreviations to full name: AML -> "acute myeloid leukemia".
  Do NOT include qualifiers like "relapsed", "refractory", "metastatic",
  "HPV-positive", "KIT-mutant", or cytogenetic markers like "t(11;14)" in this
  field — those are disease modifiers, not the diagnosis itself.
- "is_primary_diagnosis": true if this is the sample's primary disease; false if
  it is a secondary, metastasis, or co-occurring condition.
- "secondary_diagnoses": list of additional diseases or states recorded for this
  sample (e.g. metastasis site, co-morbidity, paired status). Empty list if none.
- "evidence_support": a short phrase quoting the GSM metadata that supports the
  judgment, in English. For unknown, state what is missing.

Rules:
- Judge from the GSM evidence first. The GSE context may help identify the
  disease TYPE only when the GSM evidence records a disease but does not name it
  specifically. Never use GSE context to label a non-cancer sample as cancer.
- If the recorded_cancer_subtype is already a clean cancer name, you may confirm
  it, but still verify against the GSM evidence — do not blindly copy a value
  the upstream step may have mis-extracted.
- A single sample may carry multiple diseases or states; put the primary in
  normalized_diagnosis and the rest in secondary_diagnoses.
- Do not invent DOID identifiers. The candidate_doid_terms list shows terms
  already mapped by deterministic rules; use it to pick the right standard name
  when one fits. If none fits, give your best standard name and let downstream
  code decide.

Output: {{"records":[{{...}}]}}. Return exactly one record per input sample,
covering every sample_id, in the same order. Return JSON only.

Input samples:
{json.dumps(samples, ensure_ascii=False, indent=2)}
"""
