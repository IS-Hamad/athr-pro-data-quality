-- Query examples for SQLite (run after opening database/ATHR_V21_UNIFIED.sqlite)
-- To enforce FK on any NEW write connection:
PRAGMA foreign_keys = ON;
-- Audit database and enforce referential integrity on loaded rows:
PRAGMA integrity_check;
PRAGMA foreign_key_check;

-- Executive one-row-per-project view, without erroneous many-to-many sums:
SELECT project_id, project_name, status, planned_budget_sar,
       actual_cost_to_date_sar, budget_variance_sar, task_count,
       approved_hours, hours_review_entries, incident_count
FROM v_executive_project_summary
ORDER BY budget_variance_sar DESC LIMIT 15;

-- Project financial totals without fan-out:
SELECT SUM(planned_budget_sar) AS planned_budget_sar,
       SUM(actual_cost_to_date_sar) AS actual_cost_sar,
       SUM(actual_cost_to_date_sar-planned_budget_sar) AS variance_sar
FROM pmo_projects;

-- Employee references that must be reconciled with ERP and HR owners:
SELECT r.employee_id, COUNT(t.entry_id) AS timesheet_rows
FROM v_external_employee_references r
JOIN erp_timesheets t ON t.employee_id=r.employee_id
GROUP BY r.employee_id ORDER BY timesheet_rows DESC;

-- Hours included in totals vs hours held for review:
SELECT hours_review_status, COUNT(*) AS entries,
       SUM(hours_approved_for_analysis) AS approved_hours
FROM erp_timesheets GROUP BY hours_review_status;

-- Business decisions for data owners:
SELECT priority, dataset, issue, affected_count, decision_needed
FROM business_decisions_to_confirm ORDER BY priority, dataset;

-- Last observed update date for reproducible overdue definition:
SELECT MAX(updated_date) AS snapshot_as_of_date FROM jira_tasks;
