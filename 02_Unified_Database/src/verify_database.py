#!/usr/bin/env python3
"""Read-only integrity verification for the ATHR SQLite deliverable."""
from pathlib import Path
import csv
import hashlib
import json
import sqlite3
import sys

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/'database'/'ATHR_V21_UNIFIED.sqlite'
INPUTS=ROOT/'inputs'

conn=sqlite3.connect(f'file:{DB}?mode=ro',uri=True)
conn.execute('PRAGMA foreign_keys=ON')
fail=[]
check=lambda name,condition:fail.append(name) if not condition else None
integrity=conn.execute('PRAGMA integrity_check').fetchone()[0]
fk=conn.execute('PRAGMA foreign_key_check').fetchall()
check('database_integrity',integrity=='ok')
check('foreign_key_check',len(fk)==0)
check('five_project_source_rows', conn.execute('SELECT COUNT(*) FROM pmo_projects').fetchone()[0]==320)
check('five_project_summary_rows',conn.execute('SELECT COUNT(*) FROM v_executive_project_summary').fetchone()[0]==320)
check('timesheet_to_task_project',conn.execute('''SELECT COUNT(*) FROM erp_timesheets t JOIN jira_tasks j ON j.task_id=t.task_id WHERE t.project_id<>j.project_id''').fetchone()[0]==0)
check('source_file_metadata', conn.execute('SELECT COUNT(*) FROM build_sources').fetchone()[0]==7)
check('unmatched_employee_flag_coverage', conn.execute('''SELECT COUNT(*) FROM erp_timesheets t LEFT JOIN employee_references e ON e.employee_id=t.employee_id WHERE e.employee_id IS NULL''').fetchone()[0]==0)
for name,file_name,sha,original,loaded in conn.execute('SELECT dataset,source_filename,source_sha256,source_rows,loaded_rows FROM build_sources').fetchall():
    fp=INPUTS/file_name
    if not fp.exists():fail.append(f'missing_input_{file_name}');continue
    h=hashlib.sha256()
    with fp.open('rb') as f:
        for part in iter(lambda:f.read(1024*1024),b''):h.update(part)
    check(f'checksum_{name}',h.hexdigest()==sha)
    with fp.open('r',newline='',encoding='utf-8-sig') as f:
        n=sum(1 for _ in csv.reader(f))-1
    check(f'csv_row_count_{name}',n==original==loaded)
    check(f'db_row_count_{name}', conn.execute('SELECT COUNT(*) FROM "'+name+'"').fetchone()[0]==n)

results={
  'status':'PASS' if not fail else 'FAIL',
  'integrity_check':integrity,
  'foreign_key_violations':len(fk),
  'failed_tests':fail,
  'tested_source_files':7,
  'reference_employee_ids_unmatched':conn.execute('SELECT COUNT(*) FROM employee_references WHERE in_hr=0').fetchone()[0],
  'source_tables_rows':{table:conn.execute('SELECT COUNT(*) FROM "'+table+'"').fetchone()[0] for table in ['hr_employees','pmo_projects','jira_tasks','erp_timesheets','servicedesk_incidents']},
  'total_source_rows':conn.execute('SELECT SUM(source_rows) FROM build_sources WHERE dataset IN ("hr_employees","pmo_projects","jira_tasks","erp_timesheets","servicedesk_incidents")').fetchone()[0],
}
conn.close()
print(json.dumps(results,ensure_ascii=False,indent=2))
sys.exit(0 if not fail else 1)
