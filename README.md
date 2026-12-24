# ATHR PRO V2.1 — Data Quality, Unified Database & Executive Analytics

A 24-hour challenge project built on **entirely synthetic data** simulating an IT portfolio across five source systems: HR, PMO projects, Jira tasks, ERP timesheets, and ServiceDesk incidents.

## What was built

| Stage | Deliverable | Verified result |
|---|---|---|
| ETL & data cleaning | Reproducible Python pipeline with duplicate resolution, category standardization, and row-level quality reports | 301,839 raw records → 293,428 cleaned records across 5 sources; 13,831 documented quality exceptions retained for review |
| Unified database | SQLite database with foreign-key enforcement, indexes, data dictionary, ERD, and sample queries | Integrity check OK, zero foreign-key violations, independent verification PASS |
| Machine learning | Project-cancellation risk prototype with leakage-safe features, repeated stratified cross-validation, and a model card | Best model ROC-AUC 0.623 (CV); honestly documented as exploratory only — 17 cancelled projects are too few for operational use |
| AI automation | Read-only quality gate and PMO review-queue simulation, plus an Airflow orchestration proposal | 199 projects queued for human review; zero alerts sent; automation design proposed, not deployed |
| SOP & governance | Arabic SOP/governance guide, operational checklists, and CSV log templates | Proposed procedures; production adoption requires data-owner, PMO, and security approval |
| Tableau dashboard | Executive KPIs, budget by project type, project status, and active-project risk register — [live dashboard](https://public.tableau.com/app/profile/hamad.alsirhan/viz/ATHR_PRO_FINAL_SUBMISSION/ATHRPROExecutiveOverview) | Planned budget SAR 799.7M vs actual SAR 923.3M reconciled exactly against the unified database across 320 projects |

## Honest limits

- All data are synthetic; real-world validity is not established.
- Negative and over-24 timesheet hours are held out of analytical fields pending source-owner decisions — never silently corrected.
- 311 employee IDs referenced in work logs are missing from the HR master and are flagged, not deleted or invented.
- The cancellation model is not approved for operational decisions; its precision on alerts was about 12% in holdout.
- Airflow scheduling, email/Slack alerts, and automatic Tableau refresh are design proposals, not deployed systems.
- Risk classifications in the dashboard are provisional rules, not model output.

## Repository structure

- `01_Machine_Learning/` — training code, notebook, model card, evaluation outputs
- `02_Unified_Database/` — database builder, verifier, schema, ERD, data dictionary
- `03_Data_Cleaning_ETL/` — cleaning pipeline, validation, tests, quality reports
- `04_AI_Automation/` — quality-gate simulation, executive proposal, architecture
- `05_SOP_Governance/` — SOP guide, checklists, log templates
- `06_Tableau_Dashboard/` — packaged workbook, dashboard PDF, field audit

## CV bullets

- Cleaned and unified 293,428 synthetic records from five source systems (HR, PMO, Jira, ERP, ServiceDesk) through a reproducible Python ETL pipeline, documenting 13,831 quality exceptions instead of silently discarding them.
- Built a foreign-key-enforced SQLite database with independent verification, data dictionary, and ERD; reconciled a Tableau executive dashboard exactly against it across 320 projects.
