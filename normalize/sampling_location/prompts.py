"""Evidence-only structured prompt for sampling location extraction."""
from __future__ import annotations
import json

SYSTEM = """You are a biomedical metadata curator. Judge sampling location strictly from supplied evidence. Do not use outside knowledge, cancer type, patient ID, or study title to invent an anatomical site. Return JSON only."""

def sampling_location_prompt(context: dict) -> str:
    return f"""{SYSTEM}
For every sample return exactly one record. Sampling location is the most specific supported anatomical source site, not a diagnosis, cell type, or collection method. Sampling location category is an independent coarse material category. Protocol fields such as extract_protocol and growth_protocol describe the material actually sequenced and must be used when they are explicitly linked to this sample; do not treat a study-level protocol as sample-specific unless the sample branch is clear.

Allowed categories: Blood, Bone marrow, Tumor, Ascites/Pleural fluid, Cell/tissue culture, Other biological material. If evidence is insufficient or conflicting, use a value beginning with 'unknown:' and explain why. Location may be unknown while category is resolved. Cite evidence IDs. Never infer a category only from cancer diagnosis.

Return {{"records":[{{"sample_id":"...","sampling_location":"...","sampling_location_category":"...","location_status":"resolved|unknown|conflicting","category_status":"resolved|unknown|conflicting","location_evidence_ids":[],"category_evidence_ids":[],"candidate_locations":[],"candidate_categories":[],"unknown_reason":"...","conflict_reason":"...","resolution_tier":"llm","confidence":"high|medium|low|none","tumor_material_status":"tumor|non_tumor|unknown"}}]}}.

Input:
{json.dumps(context["samples"], ensure_ascii=False, indent=2)}"""