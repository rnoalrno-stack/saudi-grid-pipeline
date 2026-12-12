"""
Run the whole pipeline in order (no Airflow/Prefect needed - out of course scope):

    python run_pipeline.py                 # all stages
    python run_pipeline.py extract         # only one stage
    python run_pipeline.py load transform model quality analysis
    python run_pipeline.py extract --force # re-download even if files exist

Stages:  extract -> load -> transform -> model -> quality -> analysis
"""
import sys
import time

from pipeline import analysis, extract, load_bronze, model, quality, transform

STAGES = ["extract", "load", "transform", "model", "quality", "analysis"]


def main(argv):
    force = "--force" in argv
    chosen = [a for a in argv if not a.startswith("--")] or STAGES
    bad = [s for s in chosen if s not in STAGES]
    if bad:
        sys.exit(f"Unknown stage(s): {bad}. Choose from {STAGES}")
    for stage in STAGES:
        if stage not in chosen:
            continue
        t0 = time.time()
        print(f"\n{'=' * 70}\nSTAGE: {stage.upper()}\n{'=' * 70}")
        if stage == "extract":
            extract.run(force=force)
        elif stage == "load":
            load_bronze.run()
        elif stage == "transform":
            transform.run()
        elif stage == "model":
            model.run()
        elif stage == "quality":
            errors = quality.run()
            if errors:
                print(f"\n!! {errors} blocking quality check(s) failed - stopping before analysis.")
                print("   Read outputs/reports/quality_report.csv")
                sys.exit(1)
        elif stage == "analysis":
            analysis.run()
        print(f"-- {stage} finished in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main(sys.argv[1:])
