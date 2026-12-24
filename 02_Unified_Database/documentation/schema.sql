-- ATHR V2.1 database schema for reference; created by src/build_database.py
PRAGMA foreign_keys=ON;

-- table: build_sources
CREATE TABLE build_sources (
         dataset TEXT PRIMARY KEY, source_filename TEXT NOT NULL,
         source_sha256 TEXT NOT NULL, source_rows INTEGER NOT NULL, loaded_rows INTEGER NOT NULL,
         built_utc TEXT NOT NULL
    ) STRICT;

-- table: business_decisions_to_confirm
CREATE TABLE business_decisions_to_confirm (
        decision_no INTEGER PRIMARY KEY, priority INTEGER, dataset TEXT, issue TEXT,
        affected_count INTEGER, current_treatment TEXT, decision_needed TEXT
    ) STRICT;

-- table: data_quality_exceptions
CREATE TABLE data_quality_exceptions (
         exception_no INTEGER PRIMARY KEY, dataset TEXT, source_row TEXT, record_key TEXT,
         column_name TEXT, source_value TEXT, issue_code TEXT, recommended_review TEXT
    ) STRICT;

-- table: employee_references
CREATE TABLE employee_references (employee_id TEXT PRIMARY KEY, in_hr INTEGER NOT NULL CHECK(in_hr IN (0,1)), source_note TEXT NOT NULL) STRICT;

-- table: erp_timesheets
CREATE TABLE "erp_timesheets" (
  "entry_id" TEXT PRIMARY KEY,
  "employee_id" TEXT,
  "project_id" TEXT,
  "task_id" TEXT,
  "work_date" TEXT,
  "hours_approved_for_analysis" REAL,
  "activity_type" TEXT,
  "hours_source_value" TEXT,
  "hours_parsed_review_only" REAL,
  "hours_review_status" TEXT,
  "quality_flags" TEXT,
  FOREIGN KEY ("employee_id") REFERENCES "employee_references"("employee_id"),
  FOREIGN KEY ("project_id") REFERENCES "pmo_projects"("project_id"),
  FOREIGN KEY ("task_id") REFERENCES "jira_tasks"("task_id")
) STRICT;

-- table: hr_employees
CREATE TABLE "hr_employees" (
  "employee_id" TEXT PRIMARY KEY,
  "full_name" TEXT,
  "department" TEXT,
  "job_title" TEXT,
  "grade" TEXT,
  "hourly_rate_sar" REAL,
  "hire_date" TEXT,
  "work_email" TEXT,
  "quality_flags" TEXT
) STRICT;

-- table: jira_tasks
CREATE TABLE "jira_tasks" (
  "task_id" TEXT PRIMARY KEY,
  "project_id" TEXT,
  "issue_type" TEXT,
  "priority" TEXT,
  "status" TEXT,
  "assignee_employee_id" TEXT,
  "created_date" TEXT,
  "due_date" TEXT,
  "resolved_date" TEXT,
  "story_points" REAL,
  "original_estimate_hours" REAL,
  "updated_date" TEXT,
  "resolved_source_value" TEXT,
  "source_version_count" INTEGER,
  "quality_flags" TEXT,
  FOREIGN KEY ("project_id") REFERENCES "pmo_projects"("project_id"),
  FOREIGN KEY ("assignee_employee_id") REFERENCES "hr_employees"("employee_id")
) STRICT;

-- table: pmo_projects
CREATE TABLE "pmo_projects" (
  "project_id" TEXT PRIMARY KEY,
  "project_name" TEXT,
  "project_type" TEXT,
  "methodology" TEXT,
  "priority" TEXT,
  "status" TEXT,
  "pm_employee_id" TEXT,
  "start_date" TEXT,
  "planned_end_date" TEXT,
  "actual_end_date" TEXT,
  "planned_budget_sar" REAL,
  "actual_cost_to_date_sar" REAL,
  "complexity_1_to_5" REAL,
  "vendor_dependent" TEXT,
  "team_size" INTEGER,
  "scope_change_requests" INTEGER,
  "planned_end_source_value" TEXT,
  "quality_flags" TEXT,
  FOREIGN KEY ("pm_employee_id") REFERENCES "hr_employees"("employee_id")
) STRICT;

-- table: servicedesk_incidents
CREATE TABLE "servicedesk_incidents" (
  "ticket_id" TEXT PRIMARY KEY,
  "project_id" TEXT,
  "severity" TEXT,
  "category" TEXT,
  "opened_date" TEXT,
  "resolved_date" TEXT,
  "resolution_hours" REAL,
  "resolution_hours_source_value" TEXT,
  "resolution_hours_parsed" REAL,
  "quality_flags" TEXT,
  FOREIGN KEY ("project_id") REFERENCES "pmo_projects"("project_id")
) STRICT;

-- table: sqlite_stat1
CREATE TABLE sqlite_stat1(tbl,idx,stat);

-- view: v_executive_project_summary
CREATE VIEW v_executive_project_summary AS
 WITH tasks AS (
    SELECT project_id, COUNT(*) task_count,
      SUM(CASE WHEN status IN ('Completed','Done','Closed','Resolved') THEN 1 ELSE 0 END) completed_tasks,
      SUM(CASE WHEN due_date IS NOT NULL AND resolved_date IS NULL AND due_date < (SELECT MAX(updated_date) FROM jira_tasks) THEN 1 ELSE 0 END) overdue_unresolved_tasks
    FROM jira_tasks GROUP BY project_id
 ), hours AS (
    SELECT project_id, COUNT(*) timesheet_entries,
        SUM(CASE WHEN hours_review_status='VALID_FOR_DAILY_ANALYSIS' THEN hours_approved_for_analysis ELSE 0 END) approved_hours,
        SUM(CASE WHEN hours_review_status!='VALID_FOR_DAILY_ANALYSIS' THEN 1 ELSE 0 END) hours_review_entries
    FROM erp_timesheets GROUP BY project_id
 ), incidents AS (
    SELECT project_id, COUNT(*) incident_count,
        SUM(CASE WHEN resolved_date IS NULL THEN 1 ELSE 0 END) open_incidents
    FROM servicedesk_incidents GROUP BY project_id
 )
 SELECT p.project_id,p.project_name,p.project_type,p.priority,p.status,p.pm_employee_id,
        p.planned_budget_sar,p.actual_cost_to_date_sar,
        (p.actual_cost_to_date_sar-p.planned_budget_sar) budget_variance_sar,
        COALESCE(t.task_count,0) task_count, COALESCE(t.completed_tasks,0) completed_tasks,
        COALESCE(t.overdue_unresolved_tasks,0) overdue_unresolved_tasks,
        COALESCE(h.timesheet_entries,0) timesheet_entries,
        COALESCE(h.approved_hours,0) approved_hours,
        COALESCE(h.hours_review_entries,0) hours_review_entries,
        COALESCE(i.incident_count,0) incident_count,COALESCE(i.open_incidents,0) open_incidents
 FROM pmo_projects p
 LEFT JOIN tasks t ON t.project_id=p.project_id
 LEFT JOIN hours h ON h.project_id=p.project_id
 LEFT JOIN incidents i ON i.project_id=p.project_id;

-- view: v_external_employee_references
CREATE VIEW v_external_employee_references AS
 SELECT employee_id, source_note FROM employee_references WHERE in_hr=0;

-- view: v_timesheet_approved_hours
CREATE VIEW v_timesheet_approved_hours AS
 SELECT entry_id, employee_id, project_id, task_id, work_date, activity_type,
        hours_approved_for_analysis AS hours
 FROM erp_timesheets WHERE hours_review_status='VALID_FOR_DAILY_ANALYSIS'
   AND hours_approved_for_analysis IS NOT NULL;

-- index: idx_erp_timesheets_employee_id
CREATE INDEX "idx_erp_timesheets_employee_id" ON "erp_timesheets" ("employee_id");

-- index: idx_erp_timesheets_hours_review_status
CREATE INDEX "idx_erp_timesheets_hours_review_status" ON "erp_timesheets" ("hours_review_status");

-- index: idx_erp_timesheets_project_id
CREATE INDEX "idx_erp_timesheets_project_id" ON "erp_timesheets" ("project_id");

-- index: idx_erp_timesheets_task_id
CREATE INDEX "idx_erp_timesheets_task_id" ON "erp_timesheets" ("task_id");

-- index: idx_erp_timesheets_work_date
CREATE INDEX "idx_erp_timesheets_work_date" ON "erp_timesheets" ("work_date");

-- index: idx_jira_tasks_assignee_employee_id
CREATE INDEX "idx_jira_tasks_assignee_employee_id" ON "jira_tasks" ("assignee_employee_id");

-- index: idx_jira_tasks_due_date
CREATE INDEX "idx_jira_tasks_due_date" ON "jira_tasks" ("due_date");

-- index: idx_jira_tasks_project_id
CREATE INDEX "idx_jira_tasks_project_id" ON "jira_tasks" ("project_id");

-- index: idx_jira_tasks_status
CREATE INDEX "idx_jira_tasks_status" ON "jira_tasks" ("status");

-- index: idx_pmo_projects_pm_employee_id
CREATE INDEX "idx_pmo_projects_pm_employee_id" ON "pmo_projects" ("pm_employee_id");

-- index: idx_pmo_projects_status
CREATE INDEX "idx_pmo_projects_status" ON "pmo_projects" ("status");

-- index: idx_servicedesk_incidents_opened_date
CREATE INDEX "idx_servicedesk_incidents_opened_date" ON "servicedesk_incidents" ("opened_date");

-- index: idx_servicedesk_incidents_project_id
CREATE INDEX "idx_servicedesk_incidents_project_id" ON "servicedesk_incidents" ("project_id");

-- index: idx_servicedesk_incidents_severity
CREATE INDEX "idx_servicedesk_incidents_severity" ON "servicedesk_incidents" ("severity");

