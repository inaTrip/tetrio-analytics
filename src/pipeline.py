"""End-to-end pipeline: ingestion -> processing -> integration -> load.

Run from the repository root:
    python -m src.pipeline                    # full run (fetches today's snapshot)
    python -m src.pipeline --skip-fetch       # reuse existing raw files (no API calls)
    python -m src.pipeline --demo-pages 3     # live demo: fetch 3 pages only,
                                              # saved to data/demo/ (raw layer untouched)
    python -m src.pipeline --simulate-failure # test the alerting: fails on purpose
"""
import argparse
import logging
import sys
import time

from src import settings
from src.ingestion import kaggle_loader, tetrio_api
from src.load import warehouse
from src.monitoring import alerts
from src.monitoring.logger import get_logger
from src.transformation import integrate
from src.storage.azure_blob import AzureStorage

log = get_logger("main")


class _WarningCounter(logging.Handler):
    """Counts WARNING (and worse) log lines during one run, for alert rule A6."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TETR.IO daily pipeline")
    parser.add_argument("--skip-fetch", action="store_true",
                        help="do not call the API; process existing raw files")
    parser.add_argument("--demo-pages", type=int, metavar="N",
                        help="demo only: fetch N pages into data/demo/ and stop")
    parser.add_argument("--simulate-failure", action="store_true",
                        help="fail on purpose to test the alerting")
    parser.add_argument("--seed-local-history", action="store_true",
                        help="import reviewed local-only raw files into Azure")
    args = parser.parse_args(argv)

    if args.seed_local_history and (settings.STORAGE_BACKEND != "azure" or args.demo_pages):
        parser.error("--seed-local-history requires a non-demo Azure run")

    if args.demo_pages:
        # Separate path: never touches the raw layer, the warehouse or alerts.
        tetrio_api.run_demo(args.demo_pages)
        return 0

    counter = _WarningCounter()
    logging.getLogger("pipeline").addHandler(counter)
    started = time.monotonic()
    log.info("Pipeline started")
    try:
        if args.simulate_failure:
            raise RuntimeError("Simulated failure (--simulate-failure) to test alerting")
        if settings.STORAGE_BACKEND not in ("local", "azure"):
            raise ValueError("STORAGE_BACKEND must be local or azure")
        storage = (AzureStorage.from_settings()
                   if settings.STORAGE_BACKEND == "azure" else None)
        if storage:
            storage.restore_raw(seed_local_history=args.seed_local_history)
        baseline = kaggle_loader.run()      # D2: one-off, skipped if present
        if storage:
            storage.persist_baseline(baseline)
        if args.skip_fetch:
            log.info("--skip-fetch: using existing raw API snapshots")
        else:
            snapshot = tetrio_api.run()     # D1: today's snapshot
            if storage:
                storage.persist_snapshot(snapshot)
        integrate.run()                     # processing + integration
        warehouse.run()                     # load: star schema in DuckDB
        if storage:
            storage.publish_curated()       # only after local build succeeds
            storage.publish_warehouse()     # private DuckDB copy for now
    except Exception as exc:
        # log.exception records the full traceback in logs/pipeline.log.
        duration = time.monotonic() - started
        log.exception("Pipeline FAILED after %.0f s", duration)
        # A1 (covers A2 "0 players" and A8 "integrity check"): critical alert.
        alerts.send_alert(alerts.CRITICAL, "Pipeline FAILED", [
            f"{type(exc).__name__}: {exc}",
            f"Stopped after {duration:.0f} s; check which stages completed",
            "Today's snapshot may be missing: fix and re-run today",
        ])
        return 1
    finally:
        logging.getLogger("pipeline").removeHandler(counter)

    duration = time.monotonic() - started
    log.info("Pipeline finished OK in %.0f s", duration)

    # Post-run checks (A3-A6). A bug here must not turn a good run into a failure.
    try:
        problems = alerts.evaluate_run(alerts.collect_metrics(duration, counter.count))
        if problems:
            for severity, text in problems:
                log.warning("Alert condition [%s]: %s", severity, text)
            alerts.send_alert(alerts.worst(problems), "Run finished with problems",
                              [text for _, text in problems])
        else:
            log.info("Post-run checks OK: no alert conditions")
    except Exception:
        log.exception("Post-run checks could not be evaluated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
