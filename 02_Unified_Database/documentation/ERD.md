# ATHR V2.1 — Database Relationship Diagram

The five principal entity tables retain all 293,428 cleaned operational records. Additional tables retain audit exceptions, required owner decisions, build provenance, and unresolved employee references.

```mermaid
erDiagram
    EMPLOYEE_REFERENCES ||--o{ ERP_TIMESHEETS : "employee_id"
    HR_EMPLOYEES ||--o{ PMO_PROJECTS : "pm_employee_id"
    HR_EMPLOYEES ||--o{ JIRA_TASKS : "assignee_employee_id"
    PMO_PROJECTS ||--o{ JIRA_TASKS : "project_id"
    PMO_PROJECTS ||--o{ ERP_TIMESHEETS : "project_id"
    PMO_PROJECTS ||--o{ SERVICEDESK_INCIDENTS : "project_id"
    JIRA_TASKS o|--o{ ERP_TIMESHEETS : "task_id (nullable)"

    EMPLOYEE_REFERENCES {
      TEXT employee_id PK
      INTEGER in_hr
      TEXT source_note
    }
    HR_EMPLOYEES {
      TEXT employee_id PK
      TEXT full_name
      TEXT department
      REAL hourly_rate_sar
    }
    PMO_PROJECTS {
      TEXT project_id PK
      TEXT pm_employee_id FK
      REAL planned_budget_sar
      REAL actual_cost_to_date_sar
    }
    JIRA_TASKS {
      TEXT task_id PK
      TEXT project_id FK
      TEXT assignee_employee_id FK
      TEXT due_date
    }
    ERP_TIMESHEETS {
      TEXT entry_id PK
      TEXT employee_id FK
      TEXT project_id FK
      TEXT task_id FK
      REAL hours_approved_for_analysis
      REAL hours_parsed_review_only
    }
    SERVICEDESK_INCIDENTS {
      TEXT ticket_id PK
      TEXT project_id FK
      TEXT resolved_date
    }
```

**Important:** `employee_references` is only a key registry, NOT an extra list of verified HR workers. Its 311 identifiers with `in_hr=0` remain unresolved. The 364 related ERP records are intact. `jira_tasks.assignee_employee_id` may be NULL; `erp_timesheets.task_id` may be NULL (11,437 rows). The database uses enforced foreign-key relationships where source values permit them; cross-project task references are checked separately.

`data_quality_exceptions`, `business_decisions_to_confirm` and `build_sources` are separate audit/provenance tables. The view `v_executive_project_summary` is one row per project; its overdue metric is calculated against the last Jira update in this frozen dataset, not the machine's current date.
