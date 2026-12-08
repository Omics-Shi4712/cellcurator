"""Cancer type extraction and DOID normalization entry point.

Usage:
    python run_cancer_axis.py \\
        --project data_projects/v5_1109 \\
        --output data_projects/<name>/normalize/cancer_subtype \\
        [--no-llm]  # skip LLM step, only deterministic tiers
        [--gse-ids GSE... ...]
        [--language en]

Reads:
    <project>/output/mapping.csv     -- GSE/GSM/original_gse_id list
    <project>/cache/gsm_cache.json
    <project>/cache/gse_cache.json

Writes:
    <output>/cancer_axis.csv      -- 7 output columns + 3 internal audit columns
    <output>/cancer_axis_summary.txt

This branch no longer reads step2's sample_info.csv. "Cancer subtype recorded
in the data source" is extracted here from each GSM's own metadata.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# path setup: allow running from any cwd
# ---------------------------------------------------------------------------

_THIS_DIR = Path(__file__).parent.resolve()
_CELLCURATOR = Path("/gpfs/hybrid/zzh/work/GEO/v5/cellcurator")

sys.path.insert(0, str(_THIS_DIR))
sys.path.insert(0, str(_CELLCURATOR))

from ontology import CancerDOIDResolver, DiseaseOntology, OBO_PATH  # noqa: E402
from pipeline import (  # noqa: E402
    deterministic_judge, run_llm_judgments, write_output_csv, write_summary,
    gsm_evidence, gse_context,
)
from models import OUTPUT_COLUMNS  # noqa: E402
from paper_attachments import PaperAttachmentIndex, gse_pmids  # noqa: E402

logging.basicConfig(
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def _setup_file_logging(log_dir: Path, project_name: str) -> None:
    """Add a file handler that writes to logs/<project>_<timestamp>.log."""
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"{project_name}_{ts}.log"
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-8s %(message)s", datefmt="%H:%M:%S"
    ))
    logging.getLogger().addHandler(fh)
    logger.info("Log file: %s", log_file)


# ---------------------------------------------------------------------------
# LLM task registration (uses cellcurator's StructuredTaskRunner)
# ---------------------------------------------------------------------------

def _build_runner_and_registry(work_dir: Path):
    """Return (runner, registry) or (None, None) if LLM is unavailable."""
    try:
        from extraction.config import load_config
        from extraction.llm import create_chat_model
        from extraction.tasks import StructuredTaskRunner, TaskRegistry, TaskSpec, TokenPolicy
        from prompts import cancer_judgment_prompt
        from models import CancerJudgmentBatch
        from llm_adapter import StructuredFallbackModel
        from extract_recorded import RecordedBatch, recorded_prompt
    except ImportError as exc:
        logger.warning("Cannot import cellcurator extraction modules: %s", exc)
        return None, None

    try:
        cfg = load_config()
    except Exception as exc:
        logger.warning("LLM config unavailable (%s); running in deterministic-only mode.", exc)
        return None, None

    model = create_chat_model(cfg.llm)
    # Some gateways reject structured-output requests with HTTP 400. Wrap the
    # model so the runner transparently falls back to a plain JSON completion.
    model = StructuredFallbackModel(model)
    registry = TaskRegistry(language="en")
    registry.register(TaskSpec(
        name="cancer_judgment",
        output_model=CancerJudgmentBatch,
        prompt_builder=cancer_judgment_prompt,
        token_policy=TokenPolicy(
            max_input_tokens=16_000,
            expected_output_tokens=2_000,
            max_records=8,
        ),
    ))
    registry.register(TaskSpec(
        name="extract_recorded",
        output_model=RecordedBatch,
        prompt_builder=recorded_prompt,
        token_policy=TokenPolicy(
            max_input_tokens=12_000,
            expected_output_tokens=1_000,
            max_records=10,
        ),
    ))
    runner = StructuredTaskRunner(
        model=model,
        work_dir=work_dir / ".cancer_axis_work" / "task_results",
        execution=cfg.execution,
    )
    return runner, registry


def _mark_unresolved(judgments: list, reason: str) -> None:
    """Fill a concrete ``unknown:`` value for samples no tier could settle.

    Never leave an empty cell: downstream consumers must be able to tell
    "not resolved" apart from "blank/no data".
    """
    for j in judgments:
        if not j.cancer_subtype:
            j.cancer_subtype = f"unknown: {reason}"
        if not j.disease_class:
            j.disease_class = "5"
        if not j.resolve_tier:
            j.resolve_tier = "unresolved"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Cancer type extraction and DOID normalization")
    ap.add_argument("--project", required=True, help="Path to data_project dir (contains cache/ and output/)")
    ap.add_argument("--output", help="Output directory; defaults to <project>/normalize/cancer_subtype")
    ap.add_argument("--no-llm", action="store_true", help="Skip LLM step; only deterministic tiers")
    ap.add_argument("--gse-ids", nargs="+", help="Restrict to specific GSE IDs")
    ap.add_argument("--language", default="en", choices=["en", "zh"], help="Unused; for future bilingual support")
    ap.add_argument("--paper-attachments", help="Paper attachment manifest; defaults to <project>/cache/paper_attachments.json")
    ap.add_argument("--paper-project-root", help="Root for relative attachment paths; defaults to --project")
    ap.add_argument("--paper-candidates", help="疾病字段候选表格清单；默认读取 <project>/query/paper_attachment_scan/matched_tables.csv")
    args = ap.parse_args()

    project = Path(args.project).resolve()
    output_dir = Path(args.output).resolve() if args.output else project / "normalize" / "cancer_subtype"
    output_dir.mkdir(parents=True, exist_ok=True)

    paper_attachments = Path(args.paper_attachments).resolve() if args.paper_attachments else project / "cache" / "paper_attachments.json"
    paper_project_root = Path(args.paper_project_root).resolve() if args.paper_project_root else project
    paper_candidates = Path(args.paper_candidates).resolve() if args.paper_candidates else project / "query" / "paper_attachment_scan" / "matched_tables.csv"

    # --- file logging ---
    log_dir = project / "normalize" / "cancer_subtype" / "logs"
    project_name = project.name
    _setup_file_logging(log_dir, project_name)

    # --- load inputs (mapping.csv + caches, no sample_info.csv) ---
    try:
        from extraction.inputs import resolve_gse_ids
    except ImportError:
        sys.exit("Cannot import extraction.inputs.resolve_gse_ids from cellcurator")

    mapping_path = project / "output" / "mapping.csv"
    gsm_cache_path = project / "cache" / "gsm_cache.json"
    gse_cache_path = project / "cache" / "gse_cache.json"

    for p in (mapping_path, gsm_cache_path, gse_cache_path):
        if not p.exists():
            sys.exit(f"Missing required file: {p}")

    logger.info("Loading mapping.csv …")
    sample_rows: list[dict[str, str]] = []
    with mapping_path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            gsm = (row.get("gsm_id") or "").strip()
            gse = (row.get("gse_id") or "").strip()
            original = (row.get("original_gse_id") or "").strip() or gse
            dataset_id = (row.get("dataset_id") or "").strip() or gse
            if gsm and gse:
                sample_rows.append({
                    "Sample ID": gsm,
                    "Source dataset": gse,
                    "Original GSE ID": original,
                    "Dataset ID": dataset_id,
                })
    logger.info("  %d samples loaded", len(sample_rows))

    # apply user's --gse-ids filter *before* resolve_gse_ids, so user can
    # request a specific super-series component
    if args.gse_ids:
        user_set = set(args.gse_ids)
        sample_rows = [r for r in sample_rows if r["Source dataset"] in user_set]
        logger.info("  %d samples after user GSE filter (%s)",
                    len(sample_rows), ", ".join(sorted(user_set)))

    # resolve_gse_ids corrects super-series GSE IDs; we apply the same filter
    # that step2 applies, but the mapping.csv rows already contain the samples
    # we need, so we just record which GSE IDs are in scope
    gse_ids_in_scope = set(resolve_gse_ids(mapping_path, args.gse_ids))

    # filter to only the samples whose gse_id was selected (after super-series correction)
    sample_rows = [r for r in sample_rows if r["Source dataset"] in gse_ids_in_scope]
    logger.info("  %d samples after super-series resolution", len(sample_rows))

    logger.info("Loading caches …")
    gsm_cache = json.loads(gsm_cache_path.read_text(encoding="utf-8"))
    gse_cache = json.loads(gse_cache_path.read_text(encoding="utf-8"))
    attachment_index = PaperAttachmentIndex(
        paper_attachments, paper_project_root, paper_candidates
    )

    # --- build ontology + resolver ---
    logger.info("Loading Disease Ontology from %s …", OBO_PATH)
    t0 = time.monotonic()
    ont = DiseaseOntology(OBO_PATH)
    logger.info("  Loaded %d cancer terms (release %s) in %.1fs",
                len(ont.index), ont.release, time.monotonic() - t0)
    resolver = CancerDOIDResolver(ont)

    # --- extract recorded field (independent of step2) ---
    logger.info("Setting up LLM runner for recorded extraction …")
    runner, registry = _build_runner_and_registry(output_dir)

    gsm_ids = [r["Sample ID"] for r in sample_rows]
    from extract_recorded import extract_recorded
    recorded_map = extract_recorded(gsm_ids, gsm_cache, runner, registry)
    logger.info("Extracted recorded field for %d samples", len(recorded_map))

    # --- deterministic pass ---
    logger.info("Running deterministic judgment on %d samples …", len(sample_rows))
    from pipeline import SampleJudgment

    judgments: list[SampleJudgment] = []
    needs_llm: list[SampleJudgment] = []

    for row in sample_rows:
        sample_id = row["Sample ID"]
        source_dataset = row["Source dataset"]
        original_gse = row["Original GSE ID"]
        dataset_id = row["Dataset ID"]

        rec_res = recorded_map.get(sample_id)
        if rec_res is None:
            recorded = "unknown: sample not in recorded extraction map"
            recorded_verbatim = recorded
        else:
            recorded = rec_res.recorded
            recorded_verbatim = recorded

        gsm_meta = gsm_cache.get(sample_id, {})
        gsm_txt = gsm_evidence(gsm_meta)

        j = deterministic_judge(
            sample_id=sample_id,
            source_dataset=source_dataset,
            original_gse=original_gse,
            recorded=recorded,
            gsm_text=gsm_txt,
            resolver=resolver,
        )
        j.dataset_id = dataset_id
        j.recorded_verbatim = recorded_verbatim
        # Supplementary XLSX labels are used only when they match this sample's
        # title/identifier.  A missing/empty attachment naturally falls back to
        # the existing GSM + GSE logic below.
        attachment = attachment_index.labels_for(
            gse_pmids(gse_cache.get(source_dataset, {})), gsm_meta
        )
        if attachment:
            from pipeline import apply_attachment_judgment
            apply_attachment_judgment(
                j, attachment.value,
                f"{attachment.file_name}:{attachment.sheet}:row:{attachment.row}",
                resolver, gsm_txt,
            )
        judgments.append(j)
        if j.needs_llm:
            needs_llm.append(j)

    det_resolved = len(judgments) - len(needs_llm)
    logger.info("Deterministic: %d resolved, %d need LLM", det_resolved, len(needs_llm))

    # --- GSE single-cohort upgrade pass -----------------------------------
    # Samples settled as det_no_evidence (GSM has no disease evidence) may
    # still be diagnosable when the GSE enrolls only disease patients with no
    # healthy control group.  Upgrade those samples to needs_llm so the LLM
    # pass can assign a disease using the GSE context.
    #
    # Patient-cohort wording ("four AML patients") also describes animal models
    # (e.g. GSE142645: an AML mouse model spanning MDS/AML stages), where the
    # study-level disease is a model rather than a patient diagnosis. Restrict
    # the upgrade to human samples.
    from pipeline import gse_is_single_cohort
    upgraded = 0
    skipped_non_human = 0
    gse_single_cohort_cache: dict[str, bool] = {}
    for j in judgments:
        if j.resolve_tier != "det_no_evidence":
            continue
        organism = str(gsm_cache.get(j.sample_id, {}).get("organism", "") or "")
        if organism and "homo sapiens" not in organism.lower():
            skipped_non_human += 1
            continue
        gse_id = j.source_dataset
        if gse_id not in gse_single_cohort_cache:
            gse_single_cohort_cache[gse_id] = gse_is_single_cohort(
                gse_cache.get(gse_id, {})
            )
        if gse_single_cohort_cache[gse_id]:
            j.needs_llm = True
            j.resolve_tier = "gse_single_cohort_upgrade"
            needs_llm.append(j)
            upgraded += 1
    if upgraded:
        logger.info("GSE single-cohort upgrade: %d samples re-routed to LLM "
                    "(skipped %d non-human)", upgraded, skipped_non_human)

    # --- LLM pass ---
    if needs_llm and not args.no_llm:
        logger.info("Running LLM judgment on %d samples …", len(needs_llm))
        t1 = time.monotonic()
        needs_llm = run_llm_judgments(
            pending=needs_llm,
            gsm_cache=gsm_cache,
            gse_cache=gse_cache,
            resolver=resolver,
            ont=ont,
            runner=runner,
            registry=registry,
        )
        logger.info("LLM pass done in %.1fs", time.monotonic() - t1)
    elif needs_llm and args.no_llm:
        logger.info("--no-llm: marking %d samples as unresolved", len(needs_llm))
        _mark_unresolved(needs_llm, "未启用 LLM，确定性层未能解析")

    # --- enforce cross-field invariants before writing -------------------
    from pipeline import enforce_invariants
    judgments = enforce_invariants(judgments, ont)

    # --- write outputs ---
    out_csv = output_dir / "cancer_axis.csv"
    out_summary = output_dir / "cancer_axis_summary.txt"
    write_output_csv(judgments, out_csv)
    write_summary(judgments, out_summary)

    logger.info("Wrote %d rows to %s", len(judgments), out_csv)
    logger.info("Summary: %s", out_summary)

    # print quick stats
    from collections import Counter
    cls = Counter(j.disease_class for j in judgments)
    doid_n = sum(1 for j in judgments if j.doid)
    print(f"\n=== Quick stats ===")
    print(f"Total rows:   {len(judgments)}")
    print(f"DOID filled:  {doid_n} ({doid_n / len(judgments) * 100:.1f}%)" if judgments else "0")
    print(f"Class 1 (cancer):  {cls['1']:5d}")
    print(f"Class 2 (neoplasm):{cls['2']:5d}")
    print(f"Class 3 (other):   {cls['3']:5d}")
    print(f"Class 4 (normal):  {cls['4']:5d}")
    print(f"Class 5 (unknown): {cls['5']:5d}")


if __name__ == "__main__":
    main()
