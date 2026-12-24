# ATHR PRO — Phase 1 Data Cleaning

## Scope
This phase produces conservative analytical snapshots from the five supplied RAW DATA CSV files. Original source files are not overwritten.

## Important cleaning decisions
- Exact duplicate rows are removed from analytical outputs and recorded in `quality_reports/duplicate_resolution_log.csv` / `data_quality_exceptions.csv`.
- PMO duplicate Project Codes are consolidated only when every standardized project attribute matches. Conflicting groups are excluded and logged for manual review.
- Jira Issue Key history is treated as version history. The row with the latest `Updated` date is retained as the current snapshot. The 1,781 superseded rows are preserved separately in `history/jira_issue_version_history.csv`.
- Categories are standardized with explicit reviewed aliases and conservative fuzzy matching. Unmapped values become `Unknown` and are logged; they are never defaulted to a seemingly valid class.
- Missing numerical values are not imputed with a median or zero.
- Project `Planned End` values earlier than `Start`, and Jira `Resolved` values earlier than `Created`, are set blank in the clean analytical field and preserved in a `Source Value` column for review.
- Timesheet `Hours` values outside 0–24 are excluded from the clean analytical `Hours` field. Their original value and parsed numeric value are retained in `Hours Source Value` and `Hours Parsed (Review Only)`; `Hours Review Status` identifies valid, negative, over-24, and missing/unparseable values. No absolute-value conversion or divide-by-10 rule is applied.
- Negative ERP hours have a dedicated analysis report and candidate-pair listing. Opposite-sign matches are candidates only; because the source lacks a reversal reference, transaction type, and posting/creation timestamps, no automatic netting or sign correction is performed.
- Negative Service Desk resolution durations are excluded from the clean analytical field and preserved in `Resolution Hours Source Value` / `Resolution Hours Parsed`.
- Missing HR employees referenced by work logs or Jira assignments are not deleted. They are flagged because they may be contractors or missing HR master records.

## Files
- `raw_data/`: original source CSVs copied unchanged for reproducibility.
- `cleaned_data/`: five cleaned CSVs.
- `quality_reports/data_quality_summary.csv`: row counts and quality-flag totals.
- `quality_reports/data_quality_exceptions.csv`: row-level review queue.
- `quality_reports/mapping_audit.csv`: source-to-standard category mapping decisions.
- `quality_reports/duplicate_resolution_log.csv`: duplicate handling decisions.
- `quality_reports/referential_integrity.csv`: foreign-key reconciliation.
- `quality_reports/business_decisions_to_confirm.csv`: outstanding business-policy decisions.
- `quality_reports/validation_checks.txt`: acceptance checks completed for Phase 1.
- `quality_reports/field_quality_profile.csv`: missingness and distinct-value profile.
- `quality_reports/negative_hours_analysis.md` and related CSV files: negative-hour evidence, potential opposite-sign matches, monthly/activity profile, and conservative handling decision.
- `quality_reports/hours_over24_analysis.md` and related CSV files: checks whether >24 values follow a ×10 scaling pattern, without applying the correction.
- `quality_reports/timesheet_hours_review.csv`: all 1,002 out-of-range time entries (negative or above 24) with source row, raw/parsed values, and a /10 hypothesis column for >24 values only.
- `history/jira_issue_version_history.csv`: non-current Jira versions retained for traceability.
- `cleaning_pipeline_v2.py`: reproducible pipeline.

## Items requiring business-owner confirmation
1. Are negative ERP timesheet hours valid correction/reversal entries? Analysis is available in `quality_reports/negative_hours_analysis.md`. They remain held out of `Hours`, not deleted, until ERP transaction metadata/source records confirm the meaning.
2. Do >24-hour values represent multi-day aggregates or an ERP export scale/decimal issue? All 252 are consistent with a /10 conversion to quarter-hour values, but 30 exact same-key matches are only supporting clues; all remain held out pending source documentation.
3. Are employee IDs not present in HR (notably higher E-numbers) contractors/external workers, or should an authoritative worker master be supplied?
4. Confirm that `معلق` in PMO means `On Hold`, not `Cancelled`.
5. Confirm whether `AI Failure` is a distinct service category; it is kept as `AI Service Failure` rather than incorrectly mapped to `API Failure`.

## Re-run
Run from this folder with Python and pandas/numpy installed:
`python cleaning_pipeline_v2.py`
