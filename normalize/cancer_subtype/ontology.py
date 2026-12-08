"""Disease Ontology utilities: index building, ancestor-based classification,
and a deterministic multi-tier resolver.

Reuses doid_local.DiseaseIndex from cancer_subtype/code for the core OBO
parsing; this module adds:
  - full parents/ancestors tables (not exposed by the original class)
  - disease_class(): DOID -> int 1–3 based on ancestry
  - CancerDOIDResolver: five-tier deterministic cascade
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

OBO_PATH = Path(__file__).parent.parent / "code" / "doid.obo"

# ---------------------------------------------------------------------------
# text normalisation (must match what DiseaseIndex uses internally)
# ---------------------------------------------------------------------------

def normalize_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", str(text or "")).lower()
    t = re.sub(r"[^0-9a-z一-鿿]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ---------------------------------------------------------------------------
# Full OBO parser (independent of doid_local to avoid its sibling import)
# ---------------------------------------------------------------------------

def _parse_obo(path: Path):
    """Return (terms, parents, cancer_ids) from doid.obo."""
    text = path.read_text(encoding="utf-8")
    terms: dict[str, dict] = {}
    parents: dict[str, list[str]] = {}
    cancer_slim: set[str] = set()

    for block in text.split("\n[Term]\n")[1:]:
        m_id = re.search(r"^id: (DOID:\d+)$", block, re.M)
        m_name = re.search(r"^name: (.+)$", block, re.M)
        if not m_id or not m_name or "\nis_obsolete: true" in block:
            continue
        doid = m_id.group(1)
        if "\nsubset: DO_cancer_slim\n" in block:
            cancer_slim.add(doid)
        terms[doid] = {
            "DOID": doid,
            "name": m_name.group(1),
            "synonyms": re.findall(r'^synonym: "(.*?)" EXACT', block, re.M),
        }
        parents[doid] = re.findall(r"^is_a: (DOID:\d+)", block, re.M)

    # expand cancer hierarchy from DOID:162
    cancer_ids: set[str] = {"DOID:162"}
    while True:
        children = {k for k, ps in parents.items() if any(p in cancer_ids for p in ps)}
        expanded = cancer_ids | children
        if expanded == cancer_ids:
            break
        cancer_ids = expanded
    cancer_ids |= cancer_slim
    return terms, parents, cancer_ids


class DiseaseOntology:
    """Full Disease Ontology with exact/synonym index and ancestor classification."""

    _CANCER_ROOT = "DOID:162"
    _NEOPLASM_ROOT = "DOID:14566"  # disease of cellular proliferation

    def __init__(self, obo_path: Path = OBO_PATH):
        self.obo_path = obo_path
        self.terms, self.parents, self.cancer_ids = _parse_obo(obo_path)
        self.release = re.search(
            r"^data-version: (.+)$", obo_path.read_text(encoding="utf-8"), re.M
        ).group(1)

        # build name/synonym index (cancer terms only)
        self.index: dict[str, dict[str, dict]] = defaultdict(dict)
        for doid in sorted(self.cancer_ids):
            term = self.terms.get(doid)
            if not term:
                continue
            for label in [term["name"], *term["synonyms"]]:
                self.index[normalize_text(label)][doid] = term

        # full-ontology index (cancer AND non-cancer terms); used to map
        # non-neoplastic diseases such as gastritis, cirrhosis, adenoma.
        self.full_index: dict[str, dict[str, dict]] = defaultdict(dict)
        for doid, term in self.terms.items():
            for label in [term["name"], *term["synonyms"]]:
                self.full_index[normalize_text(label)][doid] = term

        # ancestor cache
        self._anc_cache: dict[str, frozenset[str]] = {}

    # ------------------------------------------------------------------
    # ancestor lookup
    # ------------------------------------------------------------------

    def ancestors(self, doid: str) -> frozenset[str]:
        if doid in self._anc_cache:
            return self._anc_cache[doid]
        seen: set[str] = set()
        stack = list(self.parents.get(doid, []))
        while stack:
            p = stack.pop()
            if p in seen:
                continue
            seen.add(p)
            stack.extend(self.parents.get(p, []))
        result = frozenset(seen)
        self._anc_cache[doid] = result
        return result

    # ------------------------------------------------------------------
    # disease_class: 1 cancer, 2 neoplasm/cellular-proliferation, 3 other disease
    # ------------------------------------------------------------------

    def disease_class(self, doid: str) -> int:
        anc = self.ancestors(doid) | {doid}
        if self._CANCER_ROOT in anc:
            return 1
        if self._NEOPLASM_ROOT in anc:
            return 2
        return 3

    # ------------------------------------------------------------------
    # exact lookup
    # ------------------------------------------------------------------

    def lookup(self, query: str) -> list[dict]:
        """Return list of matching cancer term dicts (may be empty or >1)."""
        return list(self.index.get(normalize_text(query), {}).values())

    def lookup_full(self, query: str) -> list[dict]:
        """Return matching terms from the full ontology (cancer and non-cancer)."""
        return list(self.full_index.get(normalize_text(query), {}).values())


# ---------------------------------------------------------------------------
# Curated abbreviation and synonym extensions
# ---------------------------------------------------------------------------

# Abbreviation -> expanded standard name (expanded name is then looked up in
# the ontology). Kept separate from EXTRA_ALIASES so the expansion step stays
# auditable: a wrong expansion surfaces as an unresolved name, not a wrong DOID.
ABBREVIATIONS: dict[str, str] = {
    "tnbc": "triple-negative breast cancer",
    "ccrcc": "clear cell renal cell carcinoma",
    "lgg": "low grade glioma",
    "icca": "intrahepatic cholangiocarcinoma",
    "crpc": "prostate cancer",
    "hnscc": "head and neck squamous cell carcinoma",
    "nsclc": "non-small cell lung cancer",
    "sclc": "small cell lung cancer",
    "pdac": "pancreatic ductal adenocarcinoma",
    "hcc": "hepatocellular carcinoma",
    "dlbcl": "diffuse large B-cell lymphoma",
    "escc": "esophageal squamous cell carcinoma",
    "ead": "esophageal adenocarcinoma",
    "ead_c": "esophageal adenocarcinoma",
    "gbm": "glioblastoma",
    "bpdcn": "blastic plasmacytoid dendritic cell neoplasm",
    "mpnst": "malignant peripheral nerve sheath tumor",
    "aml": "acute myeloid leukemia",
    "cml": "chronic myeloid leukemia",
    "cll": "chronic lymphocytic leukemia",
    "all": "acute lymphoblastic leukemia",
    "b-all": "B-cell acute lymphoblastic leukemia",
    "t-all": "T-cell acute lymphoblastic leukemia",
    "mm": "multiple myeloma",
    "crc": "colorectal cancer",
    "hgsoc": "high-grade serous ovarian cancer",
}

EXTRA_ALIASES: dict[str, str] = {
    # abbreviation -> DOID
    "aml": "DOID:9119",
    "all": "DOID:9952",
    "cll": "DOID:1040",
    "cml": "DOID:8552",
    "nsclc": "DOID:3908",
    "sclc": "DOID:5409",
    "pdac": "DOID:3498",
    "hcc": "DOID:684",
    "dlbcl": "DOID:0050745",
    "hnscc": "DOID:5520",
    "escc": "DOID:3748",
    "tnbc": "DOID:0060081",
    "bpdcn": "DOID:0060702",
    "gbm": "DOID:3068",
    "mm": "DOID:9538",
    "crc": "DOID:9256",
    "urothelial cancer": "DOID:2671",
    "urothelial carcinoma": "DOID:2671",
    "prostatic adenocarcinoma": "DOID:2526",
    "esophageal squamous cell carcinoma": "DOID:3748",
    # common name forms not in OBO synonyms
    "gastric cancer": "DOID:10534",
    "stomach cancer": "DOID:10534",
    "liver cancer": "DOID:3571",
    "hepatocellular cancer": "DOID:684",
    "colorectal cancer": "DOID:9256",
    "colon cancer": "DOID:219",
    "pancreatic cancer": "DOID:1793",
    "ovarian cancer": "DOID:2394",
    "lung cancer": "DOID:1324",
    "breast cancer": "DOID:1612",
    "prostate cancer": "DOID:10283",
    "bladder cancer": "DOID:11054",
    "kidney cancer": "DOID:263",
    "thyroid cancer": "DOID:1781",
    "cervical cancer": "DOID:4362",
    "endometrial cancer": "DOID:1380",
    "uterine cancer": "DOID:363",
    "skin cancer": "DOID:4159",
    "brain cancer": "DOID:1319",
    "bone cancer": "DOID:184",
    # B-ALL / B-cell ALL: DOID:0080638 is "B-cell acute lymphoblastic leukemia".
    # DOID:0080630 ("B-lymphoblastic leukemia/lymphoma") carries "B-ALL" as an OBO
    # synonym so the exact-match tier would otherwise land there; override via
    # EXTRA_ALIASES (Tier 0) so the abbreviation resolves to the correct term.
    "b-all": "DOID:0080638",
    "b all": "DOID:0080638",
    "b cell acute lymphoblastic leukemia": "DOID:0080638",
    "pre b all": "DOID:0080638",
    "pre-b-all": "DOID:0080638",
    "pre b cell acute lymphoblastic leukemia": "DOID:0080638",
    "b cell all": "DOID:0080638",
    "merkel cell carcinoma": "DOID:3965",
    "malignant peripheral nerve sheath tumor": "DOID:4228",
    "mpnst": "DOID:4228",
    "blastic plasmacytoid dendritic cell neoplasm": "DOID:0060702",
    # common name variants not covered by OBO EXACT synonyms
    "high grade serous ovarian cancer": "DOID:0050933",
    "high grade serous ovarian carcinoma": "DOID:0050933",
    "high-grade serous ovarian cancer": "DOID:0050933",
    "high-grade serous ovarian carcinoma": "DOID:0050933",
    "richter transformation": "DOID:1703",
    "richters transformation": "DOID:1703",
    "richter s transformation": "DOID:1703",   # apostrophe stripped by normalize_text
    "cll richter s transformation": "DOID:1703",  # "CLL Richter's transformation"
    "cll richter transformation": "DOID:1703",
    "vestibular schwannoma": "DOID:12689",      # acoustic neuroma
    "sporadic vestibular schwannoma": "DOID:12689",
    "acoustic neuroma": "DOID:12689",
    "esophageal/gastroesophageal junction cancer": "DOID:5041",
    "esophageal gastroesophageal junction cancer": "DOID:5041",
    "gastroesophageal junction cancer": "DOID:5041",
    "gastro esophageal junction cancer": "DOID:5041",
}

# Modifier prefixes to strip before matching
_LEAD_MODIFIERS = re.compile(
    r"^(relapsed\s*/?\s*refractory|relapsed|refractory|recurrent|recurrence|"
    r"advanced|metastatic|unresectable|resectable|primary|secondary|"
    r"newly\s+diagnosed|treatment.na[ïi]ve|untreated|treatment.resistant|"
    r"drug.resistant|resistant|chemo.resistant|hormone.resistant|"
    r"castration.resistant|castration.sensitive|androgen.resistant|"
    r"early.stage|early|late.stage|late|stage\s+[ivxIVX\d]+|"
    r"pediatric|paediatric|childhood|adult|human|mouse|murine|patient|sporadic|"
    r"hpv.positive|hpv.negative|hpv\+|hpv-|hpv|"
    r"ebv.positive|ebv.negative|ebv|"
    r"mss|msi.h|mmr.deficient|mmrd|mss|"
    r"her2.positive|her2.negative|er.positive|er.negative|pr.negative|pr.positive|"
    r"triple.negative|triple.receptor.negative|"
    r"kit.mutant|kit.mutated|flt3.itd.mutated|flt3.mutated|egfrviii.positive|"
    r"idh1.wild.type|idh2.mutant|idh.mutant|"
    r"bcr.abl.positive|bcr.abl|"
    r"high.grade|low.grade|who\s+grade\s+[ivxIVX\d]+|grade\s+[ivxIVX\d]+|"
    r"favorable|unfavorable|anaplastic|diffuse|"
    r"t\(\d+;\d+\)|del\(\w+\)|inv\(\w+\)|"
    r"harboring\s+\S+|carrying\s+\S+|with\s+(bone|liver|lung|brain|lymph)\s+metastases?|"
    r"with\s+\S+\s+mutation|"
    r"unresectable\s+)[\s,/\-]*",
    re.I,
)

# Disease-noun words used for core-diagnosis extraction
_DISEASE_NOUNS = {
    "cancer", "carcinoma", "leukemia", "leukaemia", "lymphoma", "myeloma",
    "sarcoma", "tumor", "tumour", "neoplasm", "melanoma", "glioma",
    "glioblastoma", "blastoma", "adenocarcinoma", "dysplasia", "metaplasia",
    "neoplasia", "polycythemia", "macroglobulinemia", "thymoma", "mesothelioma",
    "astrocytoma", "ependymoma", "medulloblastoma", "neuroblastoma",
    "retinoblastoma", "nephroblastoma", "carcinomatosis", "myelodysplastic",
    "myeloproliferative", "syndrome",
}


# Trailing specimen/status noise: "TNBC patient", "human melanoma cells",
# "Squamous cell carcinoma tumor", "CLL active disease".
_TRAIL_MODIFIERS = re.compile(
    r"[\s,;/\-]*("
    r"patients?|subjects?|donors?|samples?|specimens?|"
    r"tumou?rs?|tissues?|cells?|biops(?:y|ies)|lines?|"
    r"active\s+disease|disease|in\s+remission|"
    r"organoids?|xenografts?|pdx|pdo|"
    r"primary|culture[sd]?|derived|"
    r"at\s+diagnosis|at\s+relapse|post[\s-]?treatment|pre[\s-]?treatment"
    r")+$",
    re.I,
)

# Pathogen names that appear inline between the qualifier and the disease name,
# e.g. "metastatic Merkel cell polyomavirus Merkel cell carcinoma". They are
# aetiology, not part of the diagnosis, so they are removed before matching.
_PATHOGEN_INLINE = re.compile(
    r"\b("
    r"merkel\s+cell\s+polyomavirus|merkel\s+cell\s+polyoma\s*virus|"
    r"mcp[yv]+|human\s+papillomavirus|hpv|ebv|epstein[\s-]barr\s+virus|"
    r"hepatitis\s+[bc]\s+virus|hcv|hbv|"
    r"human\s+t[\s-]?lymphotropic\s+virus|htlv[\s-]?1|"
    r"kaposi\s+sarcoma[\s-]associated\s+herpesvirus|kshv|hhv[\s-]?8|"
    r"polyomavirus|cytomegalovirus|cmv"
    r")\b",
    re.I,
)


def _strip_inline_pathogen(text: str) -> str:
    """Remove an inline pathogen name, collapsing leftover whitespace.

    Handles both the bare form ("metastatic Merkel cell polyomavirus Merkel
    cell carcinoma") and the parenthetical form ("MCPyV (Merkel cell
    polyomavirus) associated Merkel cell carcinoma"), where removing only the
    inner name would leave an empty "( )".
    """
    t = text
    # drop a parenthetical that is entirely a pathogen reference
    t = re.sub(r"\(\s*([^()]*)\)", lambda m: " " if _PATHOGEN_INLINE.fullmatch(m.group(1).strip()) else m.group(0), t)
    t = _PATHOGEN_INLINE.sub(" ", t)
    # tidy dangling connectives left behind: "associated", "related to", stray hyphens
    t = re.sub(r"\b(associated|related|positive|negative)\b", " ", t, flags=re.I)
    t = re.sub(r"\s*-\s*", " ", t)
    t = re.sub(r"\(\s*\)", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ,;-")


# Frequent misspellings seen in GEO metadata.
_SPELLING_FIXES = {
    "carinoma": "carcinoma",
    "carcinom": "carcinoma",
    "lymphom": "lymphoma",
    "leukaemia": "leukemia",
    "tumour": "tumor",
    "oesophageal": "esophageal",
    "haematological": "hematological",
    "leukaemic": "leukemic",
    "metastatic": "metastatic",
    "gliobastoma": "glioblastoma",
    "adenocarinoma": "adenocarcinoma",
    "squamous": "squamous",
    "squamouse": "squamous",
    "neuroendrocrine": "neuroendocrine",
}


def _fix_spelling(text: str) -> str:
    """Correct frequent GEO metadata misspellings, word by word."""
    out = []
    for word in text.split():
        core = word.strip(" ,;:()").lower()
        fixed = _SPELLING_FIXES.get(core)
        if fixed and fixed != core:
            out.append(re.sub(re.escape(core), fixed, word, flags=re.I))
        else:
            out.append(word)
    return " ".join(out)


def _strip_trailing(raw: str) -> str:
    """Drop only trailing specimen/status noise, keeping leading qualifiers.

    ``High Grade Serous Ovarian Cancer tumor`` -> ``High Grade Serous Ovarian
    Cancer``. Leading qualifiers are meaningful ("High Grade" distinguishes the
    serous subtype), so they must survive this step.
    """
    t = raw.strip(" ,;.")
    for _ in range(4):
        new = _TRAIL_MODIFIERS.sub("", t).strip(" ,;/+- ")
        if new == t:
            break
        t = new
    return t


def _strip_modifiers(raw: str) -> str:
    t = raw.strip(" ,;.")
    for _ in range(5):
        new = _LEAD_MODIFIERS.sub("", t).strip(" ,;/+- ")
        new = _TRAIL_MODIFIERS.sub("", new).strip(" ,;/+- ")
        if new == t:
            break
        t = new
    return t


def _extract_parenthetical(raw: str) -> list[str]:
    """'Full name (ABBR)' or 'ABBR (Full name)' -> [outer, inner]."""
    out: list[str] = []
    for m in re.finditer(r"\(([^()]{2,60})\)", raw):
        inner = m.group(1).strip()
        outer = raw.replace(m.group(0), "").strip(" ,;")
        if inner:
            out.append(inner)
        if outer:
            out.append(outer)
    return out


def _split_separators(raw: str) -> list[str]:
    """Split compound values on ' - ', ': ', '; ', ' / ', '/', ' and ', ' or '."""
    for sep in (" - ", ": ", "; ", " / ", "/", " and ", " or "):
        if sep in raw:
            return [p.strip() for p in raw.split(sep) if p.strip()]
    return []


def _disease_nucleus(raw: str) -> str:
    """Extract the trailing 'organ + disease-noun' phrase."""
    t = re.sub(r"\([^()]*\)", " ", raw)
    t = re.sub(r"[^0-9a-zA-Z\s\-]", " ", t)
    words = t.split()
    if not words:
        return ""
    noun_positions = [i for i, w in enumerate(words) if w.lower() in _DISEASE_NOUNS]
    if not noun_positions:
        return ""
    last = noun_positions[-1]
    start = last
    while start > 0:
        prev = words[start - 1].lower()
        if re.fullmatch(r"[a-z][a-z\-]{2,}", prev) and prev not in _DISEASE_NOUNS \
                and not re.fullmatch(r"(high|low|grade|poorly|well|moderately|ii|iii|iv)", prev):
            start -= 1
            if last - start >= 4:
                break
        else:
            break
    return " ".join(words[start: last + 1])


# ---------------------------------------------------------------------------
# Negation / healthy / non-cancer guard
# ---------------------------------------------------------------------------

_NEG_PATTERN = re.compile(
    r"\b(no\s+cancer|non-?cancer\w*|non-?tumou?r\w*|no\s+tumou?r|"
    r"no\s+malignan\w*|healthy(\s+donor)?|normal\s+(tissue|donor|sample|control|"
    r"organoid|retina|brain|adjacent|lung|kidney|liver|colon|gastric|"
    r"adjacent\s+tissue|cell)?|adjacent\s+normal|adjacent\s+non.?tumou?r|"
    r"paracancerous|non-?tumou?r\s+involve\w*|disease.free|unaffected|"
    r"without\s+cancer|without\s+tumou?r|no\s+diagnos\w*|"
    r"control\s*\(non.?cancer\w*|non.cancer\s+adult|non.cancer\s+control|"
    r"no\s+cancer\s+subtype\s+applies)\b",
    re.I,
)
_POS_OVERRIDE = re.compile(
    r"\b(harboring|with\s+(cancer|tumou?r|carcinoma)|diagnosed\s+with)\b", re.I
)

NON_CANCER_DISEASES = re.compile(
    r"\b(gastritis|metaplasia|cirrhosis|fibrosis|hepatitis|colitis|"
    r"dysplasia|hyperplasia|inflammation|inflammatory\s+bowel|"
    r"adenoma|polyp|lesion|atrophy|atrophic|"
    r"intraepithelial\s+neoplasia|carcinoma\s+in\s+situ|in\s+situ|"
    r"precancerous|precursor|benign|leiomyoma|meningioma)\b",
    re.I,
)


def is_negation_or_healthy(text: str) -> bool:
    """True when the text is primarily about healthy/normal/non-cancer state."""
    return bool(_NEG_PATTERN.search(text)) and not bool(_POS_OVERRIDE.search(text))


def has_non_cancer_disease(text: str) -> bool:
    return bool(NON_CANCER_DISEASES.search(text))


# ---------------------------------------------------------------------------
# CancerDOIDResolver: deterministic five-tier cascade
# ---------------------------------------------------------------------------

class ResolveResult:
    __slots__ = ("tier", "doid", "canonical_name", "confidence")

    def __init__(self, tier: str, doid: Optional[str], canonical_name: Optional[str],
                 confidence: str = "high"):
        self.tier = tier
        self.doid = doid
        self.canonical_name = canonical_name
        self.confidence = confidence  # high | medium | low

    def __repr__(self):
        return f"ResolveResult(tier={self.tier!r}, doid={self.doid!r}, name={self.canonical_name!r})"


# Generic / umbrella terms that do not exist as standalone DOID nodes but whose
# meaning is fully captured by one existing parent term. DOID only curates
# specific subtypes for these families (e.g. "brain glioma" but no bare
# "glioma"), so exact lookup fails on the umbrella name.
# key -> (target DOID, is_broad)
BROAD_TERM_ALIASES: dict[str, tuple[str, bool]] = {
    # CNS
    "glioma": ("DOID:0060108", False),          # brain glioma
    "ependymoma": ("DOID:7497", False),         # brain ependymoma
    "glioblastoma multiforme": ("DOID:3068", False),
    "medulloblastoma": ("DOID:0050902", False),
    "oligodendroglioma": ("DOID:3181", False),
    # mesothelioma
    "mesothelioma": ("DOID:1790", False),       # malignant mesothelioma
    "malignant mesothelioma": ("DOID:1790", False),
    # renal embryonal
    "wilms tumor": ("DOID:2154", False),        # nephroblastoma
    "wilms' tumor": ("DOID:2154", False),
    "anaplastic wilms tumor": ("DOID:5176", False),   # renal Wilms' tumor
    "favorable wilms tumor": ("DOID:5176", False),
    # ovarian (DOID has no "high-grade serous" node)
    "high-grade serous ovarian cancer": ("DOID:0050933", False),
    "high-grade serous ovarian carcinoma": ("DOID:0050933", False),
    "hgsoc": ("DOID:0050933", False),
    "high grade serous ovarian cancer": ("DOID:0050933", False),
    # myeloid umbrella
    "myeloid malignancy": ("DOID:0070004", False),   # myeloid neoplasm
    "myeloid neoplasm": ("DOID:0070004", False),
    # lymphoma transformation
    "richter transformation": ("DOID:1703", False),  # Richter's syndrome
    "richter's transformation": ("DOID:1703", False),
    "richter syndrome": ("DOID:1703", False),
    # ALL variants
    "precursor b-cell acute lymphoblastic leukemia": ("DOID:0080638", False),
    "precursor b cell acute lymphoblastic leukemia": ("DOID:0080638", False),
    "b-cell acute lymphoblastic leukemia": ("DOID:0080638", False),
    "b cell acute lymphoblastic leukemia": ("DOID:0080638", False),
    # cholangio
    "distal cholangiocarcinoma": ("DOID:4947", False),  # cholangiocarcinoma
    "dcca": ("DOID:4947", False),
    # lung
    "multiple primary lung cancer": ("DOID:1324", False),  # lung cancer
    "multiple primary lung cancers": ("DOID:1324", False),
    "mplc": ("DOID:1324", False),
    # junction
    "esophageal/gastroesophageal junction cancer": ("DOID:5041", False),
    "esophageal gastroesophageal junction cancer": ("DOID:5041", False),
    # broad umbrella terms — NOT mapped: a term this generic carries no
    # discriminating DOID, so it is reported as unresolved and downgraded to
    # unknown by the caller rather than collapsing into DOID:162.
    "solid tumor": (None, True),
    "solid tumour": (None, True),
    "metastatic solid tumor": (None, True),
    "metastatic solid tumors": (None, True),
    "metastatic solid tumour": (None, True),
    "metastatic solid tumours": (None, True),
    "malignancy": (None, True),
    "malignancies": (None, True),
    "cancer": (None, True),
    "cancers": (None, True),
    "tumor": (None, True),
    "tumors": (None, True),
    "tumour": (None, True),
    "tumours": (None, True),
    "neoplasm": (None, True),
    "neoplasms": (None, True),
}


class CancerDOIDResolver:
    """Deterministic DOID resolver; never makes LLM calls."""

    def __init__(self, ontology: DiseaseOntology):
        self.ont = ontology
        # merge built-in aliases with extra aliases, verifying they exist
        self._aliases: dict[str, str] = {}
        for norm_key, doid in EXTRA_ALIASES.items():
            if doid in self.ont.terms:
                self._aliases[normalize_text(norm_key)] = doid
        # umbrella terms -> curated parent DOID; validated at construction so a
        # stale identifier fails loudly instead of silently mislabelling samples
        self._broad_aliases: dict[str, tuple[Optional[str], bool]] = {}
        for norm_key, (doid, is_broad) in BROAD_TERM_ALIASES.items():
            # None target means "deliberately too broad to map"
            if doid is not None and doid not in self.ont.terms:
                raise ValueError(f"Broad alias targets a missing term: {doid} ({norm_key})")
            self._broad_aliases[normalize_text(norm_key)] = (doid, is_broad)
        self._resolve_cache: dict[tuple[str, bool], ResolveResult] = {}

    def _lookup_one(self, text: str) -> Optional[dict]:
        """Return a single unambiguous cancer term or None.

        EXTRA_ALIASES overrides are checked BEFORE the OBO cancer index, so a
        curated correction wins even when the OBO itself carries the term as an
        exact synonym of a different (wrong) node. This is how B-ALL is steered
        to DOID:0080638 instead of the OBO-synonymned DOID:0080630.
        """
        key = normalize_text(text)
        if key in self._aliases:
            doid = self._aliases[key]
            return self.ont.terms.get(doid)
        hits = self.ont.lookup(text)
        if len(hits) == 1:
            return hits[0]
        return None

    def _lookup_one_full(self, text: str) -> Optional[dict]:
        """Return a single unambiguous term from the full ontology.

        Used for non-neoplastic diseases (gastritis, cirrhosis, adenoma) that the
        cancer-only index does not carry.
        """
        hits = self.ont.lookup_full(text)
        if len(hits) == 1:
            return hits[0]
        return None

    def _candidates(self, raw: str) -> list[str]:
        """Generate a ranked list of string variants to try."""
        seen: list[str] = [raw]
        # parenthetical splits
        seen.extend(_extract_parenthetical(raw))
        # separator splits
        seen.extend(_split_separators(raw))
        # modifier stripping
        stripped = _strip_modifiers(raw)
        if stripped and stripped != raw:
            seen.append(stripped)
            seen.extend(_extract_parenthetical(stripped))
        return [v for i, v in enumerate(seen) if v and v not in seen[:i]]

    def resolve(self, raw: str, allow_non_cancer: bool = False) -> ResolveResult:
        """Deterministic resolution; never raises. Results are memoised.

        Args:
            raw: the diagnosis string to resolve.
            allow_non_cancer: when True, fall back to the full ontology after the
                cancer index fails. Use this only for values already established as
                non-neoplastic diseases (gastritis, cirrhosis, adenoma), never for
                bare organ names like "Liver".
        """
        if not raw or not raw.strip():
            return ResolveResult("empty", None, None)
        key = (raw, allow_non_cancer)
        if key in self._resolve_cache:
            return self._resolve_cache[key]
        result = self._resolve_inner(raw, allow_non_cancer)
        self._resolve_cache[key] = result
        return result

    def _resolve_inner(self, raw: str, allow_non_cancer: bool = False) -> ResolveResult:

        # --- Tier 0: negation / healthy guard --------------------------
        if is_negation_or_healthy(raw):
            return ResolveResult("healthy_negation", None, None)

        # --- Tier 0b: refused broad terms -----------------------------
        # Must run before exact matching: several of these names ("cancer",
        # "neoplasm") ARE literal DOID node labels (DOID:162, DOID:14566), so
        # exact lookup would otherwise collapse them into a non-discriminating
        # root. They are reported as too_broad and downgraded to unknown.
        for cand in self._candidates(raw):
            hit = self._broad_aliases.get(normalize_text(cand))
            if hit and hit[0] is None:
                return ResolveResult("too_broad", None, None)

        # --- Tier 1: exact match (name + EXACT synonym + aliases) ------
        for cand in self._candidates(raw):
            term = self._lookup_one(cand)
            if term:
                return ResolveResult("exact", term["DOID"], term["name"])

        # --- Tier 1b: curated umbrella-term aliases --------------------
        # Handles families where DOID curates only specific subtypes and has no
        # bare parent node (e.g. "glioma" -> "brain glioma"). Entries with a
        # None target are broad terms we deliberately refuse to map, because
        # collapsing them into DOID:162 carries no discriminating information.
        for cand in self._candidates(raw):
            hit = self._broad_aliases.get(normalize_text(cand))
            if hit:
                doid, is_broad = hit
                if doid is None:
                    return ResolveResult("too_broad", None, None)
                if doid not in self.ont.terms:
                    continue
                return ResolveResult(
                    "broad_alias", doid, self.ont.terms[doid]["name"],
                    confidence="medium",
                )

        # --- Tier 2: trailing-noise strip then exact -------------------
        # Must precede full modifier stripping: leading qualifiers such as
        # "High Grade" distinguish subtypes and must survive this step.
        trailing = _strip_trailing(raw)
        if trailing and trailing != raw:
            for cand in [trailing, *_extract_parenthetical(trailing)]:
                term = self._lookup_one(cand) or self._lookup_one(_fix_spelling(cand))
                if term:
                    return ResolveResult("trailing_strip", term["DOID"], term["name"])

        # --- Tier 2b: spelling-corrected exact ------------------------
        repaired = _fix_spelling(raw)
        if repaired != raw:
            for cand in self._candidates(repaired):
                term = self._lookup_one(cand)
                if term:
                    return ResolveResult("spelling_fix", term["DOID"], term["name"])

        # --- Tier 2b2: inline pathogen removed then exact -------------
        # "metastatic Merkel cell polyomavirus Merkel cell carcinoma" carries
        # an aetiological agent between qualifier and diagnosis; drop it and
        # re-resolve the remaining qualifier+diagnosis.
        depath = _strip_inline_pathogen(raw)
        if depath and depath != raw:
            for cand in (depath, _strip_modifiers(depath), _strip_trailing(depath)):
                for c in self._candidates(cand):
                    term = self._lookup_one(c)
                    if term:
                        return ResolveResult("pathogen_strip", term["DOID"], term["name"])

        # --- Tier 2c: modifier-stripped then exact ---------------------
        stripped = _strip_modifiers(raw)
        for cand in self._candidates(stripped):
            term = self._lookup_one(cand) or self._lookup_one(_fix_spelling(cand))
            if term:
                return ResolveResult("modifier_strip", term["DOID"], term["name"])

        # --- Tier 2d: abbreviation expansion --------------------------
        for cand in self._candidates(_strip_trailing(raw)):
            expansion = ABBREVIATIONS.get(normalize_text(cand))
            if expansion:
                term = self._lookup_one(expansion)
                if term:
                    return ResolveResult("abbreviation", term["DOID"], term["name"])

        # --- Tier 3: disease-nucleus extraction ------------------------
        nucleus = _disease_nucleus(stripped) or _disease_nucleus(raw)
        if nucleus:
            term = self._lookup_one(nucleus)
            if term:
                return ResolveResult("nucleus", term["DOID"], term["name"],
                                     confidence="medium")

        # --- Tier 4: fuzzy match on nucleus or stripped ----------------
        query = normalize_text(nucleus or stripped or raw)
        if len(query) >= 6:
            best_key, best_score = None, 0.0
            for label in self.ont.index:
                if abs(len(label) - len(query)) > 20:
                    continue
                s = SequenceMatcher(None, query, label).ratio()
                if s > best_score:
                    best_key, best_score = label, s
            if best_key and best_score >= 0.88 and len(self.ont.index[best_key]) == 1:
                doid = next(iter(self.ont.index[best_key]))
                term = self.ont.terms[doid]
                # safety: reject if nucleus contains negation marker
                if not is_negation_or_healthy(nucleus or stripped):
                    return ResolveResult(
                        f"fuzzy({best_score:.2f})", term["DOID"], term["name"],
                        confidence="medium",
                    )

        # --- Tier 5: full-ontology fallback (non-cancer disease) -------
        # Only reached when the caller has already established that the value
        # describes a disease rather than a bare organ or a cancer name.
        if allow_non_cancer:
            for cand in (raw, stripped, nucleus):
                if not cand:
                    continue
                term = self._lookup_one_full(cand)
                if term:
                    return ResolveResult("non_cancer_exact", term["DOID"], term["name"],
                                         confidence="high")
            # modifier-stripped full lookup, e.g. "chronic atrophic gastritis"
            # -> "atrophic gastritis"
            for cand in _strip_leading_qualifiers(raw):
                term = self._lookup_one_full(cand)
                if term:
                    return ResolveResult("non_cancer_strip", term["DOID"], term["name"],
                                         confidence="medium")

        return ResolveResult("unresolved", None, None)


_LEADING_QUALIFIERS = re.compile(
    r"^(chronic|acute|severe|mild|moderate|early|late|advanced|primary|secondary|"
    r"recurrent|persistent|active|inactive|symptomatic|asymptomatic)\s+",
    re.I,
)


def _strip_leading_qualifiers(raw: str) -> list[str]:
    """Progressively drop clinical qualifiers: 'chronic atrophic gastritis'
    -> ['atrophic gastritis']."""
    out: list[str] = []
    t = raw.strip(" ,;.")
    for _ in range(4):
        new = _LEADING_QUALIFIERS.sub("", t).strip(" ,;/+-")
        if not new or new == t:
            break
        out.append(new)
        t = new
    return out
