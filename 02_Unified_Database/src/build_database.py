#!/usr/bin/env python3
"""ATHR V2.1: build a reproducible, validated SQLite data mart from the five cleaned CSVs.

Standard-library only; keeps cleaned source CSVs intact. Run from any working directory.
"""
from __future__ import annotations
import argparse
import csv
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUTS = ROOT / 'inputs'
DEFAULT_DB = ROOT / 'database' / 'ATHR_V21_UNIFIED.sqlite'
DOC_DIR = ROOT / 'documentation'
REPORT_DIR = ROOT / 'reports'

# (table, filename, original CSV column -> canonical SQL name and SQL type, primary key)
DATASETS = [
    ('hr_employees', 'hr_employees_CLEANED.csv', [
        ('Emp No','employee_id','TEXT'),('Full Name','full_name','TEXT'),('Department','department','TEXT'),
        ('Job Title','job_title','TEXT'),('Grade','grade','TEXT'),('Hourly Rate (SAR)','hourly_rate_sar','REAL'),
        ('Hire Date','hire_date','DATE'),('Work Email','work_email','TEXT'),('Quality Flags','quality_flags','TEXT')], 'employee_id'),
    ('pmo_projects', 'pmo_projects_CLEANED.csv', [
        ('Project Code','project_id','TEXT'),('Project Name','project_name','TEXT'),('Type','project_type','TEXT'),
        ('Methodology','methodology','TEXT'),('Priority','priority','TEXT'),('Status','status','TEXT'),
        ('PM Emp No','pm_employee_id','TEXT'),('Start','start_date','DATE'),('Planned End','planned_end_date','DATE'),
        ('Actual End','actual_end_date','DATE'),('Planned Budget','planned_budget_sar','REAL'),
        ('Actual Cost (to date)','actual_cost_to_date_sar','REAL'),('Complexity (1-5)','complexity_1_to_5','REAL'),
        ('Vendor Dependent','vendor_dependent','TEXT'),('Team Size','team_size','INTEGER'),
        ('Scope Change Requests','scope_change_requests','INTEGER'),('Planned End Source Value','planned_end_source_value','TEXT'),
        ('Quality Flags','quality_flags','TEXT')], 'project_id'),
    ('jira_tasks', 'jira_tasks_CLEANED.csv', [
        ('Issue Key','task_id','TEXT'),('Project Key','project_id','TEXT'),('Issue Type','issue_type','TEXT'),
        ('Priority','priority','TEXT'),('Status','status','TEXT'),('Assignee ID','assignee_employee_id','TEXT'),
        ('Created','created_date','DATE'),('Due Date','due_date','DATE'),('Resolved','resolved_date','DATE'),
        ('Story Points','story_points','REAL'),('Original Estimate (h)','original_estimate_hours','REAL'),
        ('Updated','updated_date','DATE'),('Resolved Source Value','resolved_source_value','TEXT'),
        ('Source Version Count','source_version_count','INTEGER'),('Quality Flags','quality_flags','TEXT')], 'task_id'),
    ('erp_timesheets', 'erp_timesheets_CLEANED.csv', [
        ('Entry ID','entry_id','TEXT'),('Employee','employee_id','TEXT'),('Project','project_id','TEXT'),
        ('Task Ref','task_id','TEXT'),('Date','work_date','DATE'),('Hours','hours_approved_for_analysis','REAL'),
        ('Activity Type','activity_type','TEXT'),('Hours Source Value','hours_source_value','TEXT'),
        ('Hours Parsed (Review Only)','hours_parsed_review_only','REAL'),
        ('Hours Review Status','hours_review_status','TEXT'),('Quality Flags','quality_flags','TEXT')], 'entry_id'),
    ('servicedesk_incidents', 'servicedesk_incidents_CLEANED.csv', [
        ('Ticket','ticket_id','TEXT'),('Project','project_id','TEXT'),('Severity','severity','TEXT'),
        ('Category','category','TEXT'),('Opened','opened_date','DATE'),('Resolved','resolved_date','DATE'),
        ('Resolution Hours','resolution_hours','REAL'),('Resolution Hours Source Value','resolution_hours_source_value','TEXT'),
        ('Resolution Hours Parsed','resolution_hours_parsed','REAL'),('Quality Flags','quality_flags','TEXT')], 'ticket_id'),
]

FOREIGN_KEYS = {
  'pmo_projects': [('pm_employee_id','hr_employees','employee_id')],
  'jira_tasks': [('project_id','pmo_projects','project_id'),('assignee_employee_id','hr_employees','employee_id')],
  'erp_timesheets': [('employee_id','employee_references','employee_id'),('project_id','pmo_projects','project_id'),('task_id','jira_tasks','task_id')],
  'servicedesk_incidents': [('project_id','pmo_projects','project_id')],
}

EXTRA_FK_INDEXES = {
  'pmo_projects':['pm_employee_id','status'],
  'jira_tasks':['project_id','assignee_employee_id','due_date','status'],
  'erp_timesheets':['employee_id','project_id','task_id','work_date','hours_review_status'],
  'servicedesk_incidents':['project_id','opened_date','severity'],
}

def q(name):
    return '"' + name.replace('"', '""') + '"'

def file_hash(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):
            h.update(block)
    return h.hexdigest()

def cast_value(raw, sqltype, *, table, field, row):
    if raw == '': return None
    if sqltype=='TEXT': return raw
    if sqltype=='DATE':
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',raw):raise ValueError('date is not YYYY-MM-DD')
            date.fromisoformat(raw)
        except ValueError as e:raise ValueError(f'{table}, source row {row}, {field}={raw!r}: {e}') from e
        return raw
    if sqltype=='REAL':
        try:return float(raw)
        except ValueError as e:raise ValueError(f'{table}, source row {row}, {field}={raw!r}: invalid real') from e
    if sqltype=='INTEGER':
        try:
            n=float(raw)
            if not n.is_integer():raise ValueError('not an integer')
            return int(n)
        except ValueError as e:raise ValueError(f'{table}, source row {row}, {field}={raw!r}: invalid integer') from e
    raise AssertionError(sqltype)

def create_schema(conn):
    conn.execute('CREATE TABLE employee_references (employee_id TEXT PRIMARY KEY, in_hr INTEGER NOT NULL CHECK(in_hr IN (0,1)), source_note TEXT NOT NULL) STRICT')
    for table,filename,cols,pk in DATASETS:
        definitions=[]
        for original, name, typ in cols:
            sqltype='TEXT' if typ=='DATE' else typ
            definitions.append(f'{q(name)} {sqltype}' + (' PRIMARY KEY' if name == pk else ''))
        for field,target,key in FOREIGN_KEYS.get(table,[]):
            definitions.append(f'FOREIGN KEY ({q(field)}) REFERENCES {q(target)}({q(key)})')
        conn.execute(f'CREATE TABLE {q(table)} (\n  '+',\n  '.join(definitions)+'\n) STRICT')
    conn.execute('''CREATE TABLE data_quality_exceptions (
         exception_no INTEGER PRIMARY KEY, dataset TEXT, source_row TEXT, record_key TEXT,
         column_name TEXT, source_value TEXT, issue_code TEXT, recommended_review TEXT
    ) STRICT''')
    conn.execute('''CREATE TABLE business_decisions_to_confirm (
        decision_no INTEGER PRIMARY KEY, priority INTEGER, dataset TEXT, issue TEXT,
        affected_count INTEGER, current_treatment TEXT, decision_needed TEXT
    ) STRICT''')
    conn.execute('''CREATE TABLE build_sources (
         dataset TEXT PRIMARY KEY, source_filename TEXT NOT NULL,
         source_sha256 TEXT NOT NULL, source_rows INTEGER NOT NULL, loaded_rows INTEGER NOT NULL,
         built_utc TEXT NOT NULL
    ) STRICT''')

    conn.executescript('''
CREATE VIEW v_external_employee_references AS
 SELECT employee_id, source_note FROM employee_references WHERE in_hr=0;
CREATE VIEW v_timesheet_approved_hours AS
 SELECT entry_id, employee_id, project_id, task_id, work_date, activity_type,
        hours_approved_for_analysis AS hours
 FROM erp_timesheets WHERE hours_review_status='VALID_FOR_DAILY_ANALYSIS'
   AND hours_approved_for_analysis IS NOT NULL;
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
    ''')
    for table,cols in EXTRA_FK_INDEXES.items():
        for col in cols:
            conn.execute(f'CREATE INDEX {q("idx_"+table+"_"+col)} ON {q(table)} ({q(col)})')

def insert_csv(conn, input_dir, dataset, file, columns, pk):
    path = input_dir/file
    if not path.is_file():raise FileNotFoundError(path)
    names=[name for _,name,_ in columns]
    sql=f'INSERT INTO {q(dataset)} ('+','.join(map(q,names))+') VALUES ('+','.join('?'*len(columns))+')'
    n=0; buf=[]
    with path.open('r',encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        expected=[c[0] for c in columns]
        if reader.fieldnames!=expected:
            raise ValueError(f'{file}: CSV headers do not match expected schema. Actual: {reader.fieldnames!r}')
        for number,rec in enumerate(reader,start=2):
            vals=[cast_value(rec[old],type_,table=dataset,field=old,row=number) for old,_,type_ in columns]
            if vals[names.index(pk)] is None:raise ValueError(f'{file}: blank PK at source row {number}')
            buf.append(vals);n+=1
            if len(buf)==4000:
                conn.executemany(sql,buf);buf.clear()
        if buf:conn.executemany(sql,buf)
    conn.execute('INSERT INTO build_sources VALUES (?,?,?,?,?,?)',
                 (dataset,file,file_hash(path),n,n,datetime.now(timezone.utc).isoformat()))
    return n

def load_references(conn,inputs):
    hr_path=inputs/'hr_employees_CLEANED.csv'
    ts_path=inputs/'erp_timesheets_CLEANED.csv'
    with hr_path.open(encoding='utf-8-sig',newline='') as f:
        known={x['Emp No'] for x in csv.DictReader(f)}
    with ts_path.open(encoding='utf-8-sig',newline='') as f:
        referenced={x['Employee'] for x in csv.DictReader(f) if x['Employee']}
    external=referenced-known
    rows=[(i,1,'HR employee master') for i in known]
    rows.extend((i,0,'Unmatched timesheet reference: requires HR/ERP owner confirmation') for i in external)
    conn.executemany('INSERT INTO employee_references VALUES (?,?,?)',sorted(rows))
    return len(external)

def load_support(conn, inputs):
    specs = [
      ('data_quality_exceptions.csv','data_quality_exceptions',
        ['Dataset','Source Row','Record Key','Column','Source Value','Issue Code','Recommended Review']),
      ('business_decisions_to_confirm.csv','business_decisions_to_confirm',
        ['Priority','Dataset','Issue','Count','Current Treatment','Decision Needed'])
    ]
    for name,table,expected in specs:
        path=inputs/name
        with path.open(encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f)
            if reader.fieldnames!=expected:raise ValueError(f'{name}: unexpected audit headers')
            data=[]
            for row in reader:
                raw=[row[c] or None for c in expected]
                if table=='business_decisions_to_confirm':
                    raw[0]=int(raw[0]) if raw[0] else None
                    raw[3]=int(raw[3]) if raw[3] else None
                data.append(tuple(raw))
        conn.executemany(f'INSERT INTO {table} VALUES ('+','.join('?'*(len(expected)+1))+')',[(i,*r) for i,r in enumerate(data,start=1)])
        conn.execute('INSERT INTO build_sources VALUES (?,?,?,?,?,?)',
                     (table,name,file_hash(path),len(data),len(data),datetime.now(timezone.utc).isoformat()))

def inspect_db(conn):
    result={}
    result['sqlite_integrity_check']=conn.execute('PRAGMA integrity_check').fetchone()[0]
    result['foreign_key_violations']=[list(x) for x in conn.execute('PRAGMA foreign_key_check').fetchall()]
    result['source_counts']={name:conn.execute(f'SELECT COUNT(*) FROM {q(name)}').fetchone()[0] for name,*_ in DATASETS}
    result['quality_exceptions']=conn.execute('SELECT COUNT(*) FROM data_quality_exceptions').fetchone()[0]
    result['unmatched_employee_ids']=conn.execute('SELECT COUNT(*) FROM employee_references WHERE in_hr=0').fetchone()[0]
    result['unmatched_timesheet_rows']=conn.execute('''SELECT COUNT(*) FROM erp_timesheets t JOIN employee_references e ON e.employee_id=t.employee_id WHERE e.in_hr=0''').fetchone()[0]
    result['timesheet_rows_pending_hours_review']=conn.execute('''SELECT COUNT(*) FROM erp_timesheets WHERE hours_review_status != 'VALID_FOR_DAILY_ANALYSIS' ''').fetchone()[0]
    result['timesheet_rows_missing_task_ref']=conn.execute('SELECT COUNT(*) FROM erp_timesheets WHERE task_id IS NULL').fetchone()[0]
    result['timesheet_task_project_mismatches']=conn.execute('''SELECT COUNT(*) FROM erp_timesheets t JOIN jira_tasks j ON t.task_id=j.task_id WHERE t.project_id!=j.project_id''').fetchone()[0]
    result['project_summary_rows']=conn.execute('SELECT COUNT(*) FROM v_executive_project_summary').fetchone()[0]
    result['snapshot_as_of_date']=conn.execute('SELECT MAX(updated_date) FROM jira_tasks').fetchone()[0]
    result['planned_budget_sar']=conn.execute('SELECT SUM(planned_budget_sar) FROM pmo_projects').fetchone()[0]
    result['actual_cost_sar']=conn.execute('SELECT SUM(actual_cost_to_date_sar) FROM pmo_projects').fetchone()[0]
    result['approved_hours_total']=conn.execute('SELECT SUM(hours) FROM v_timesheet_approved_hours').fetchone()[0]
    result['fk_enforcement']=conn.execute('PRAGMA foreign_keys').fetchone()[0]
    result['source_sha256']={r[0]:r[1] for r in conn.execute('SELECT dataset,source_sha256 FROM build_sources')}
    if result['sqlite_integrity_check']!='ok' or result['foreign_key_violations'] or result['timesheet_task_project_mismatches']:
        raise RuntimeError('Critical data integrity check failed: '+json.dumps(result,ensure_ascii=False))
    return result

def write_dictionary(out):
    with out.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['table','column_name','sqlite_type','nullable','primary_key','source_column','source_csv','notes'])
        w.writerow(['employee_references','employee_id','TEXT','no','yes','derived','HR and ERP','Reference IDs, including unmatched ERP IDs'])
        w.writerow(['employee_references','in_hr','INTEGER','no','no','derived','HR and ERP','1 = in HR master; 0 = unresolved identifier'])
        w.writerow(['employee_references','source_note','TEXT','no','no','derived','HR and ERP','Not an imputed employee profile'])
        for tbl,file,cols,pk in DATASETS:
            for original,col,typ in cols:
                w.writerow([tbl,col,'TEXT (ISO-8601 date)' if typ=='DATE' else typ,'no' if col==pk else 'yes',
                            'yes' if col==pk else 'no',original,file,
                            'Review-only; not suitable for daily totals' if col=='hours_parsed_review_only' else
                            'Analytical hours only; NULL on flagged entries' if col=='hours_approved_for_analysis' else
                            'Original source text retained' if col in ('hours_source_value','resolution_hours_source_value','resolved_source_value','planned_end_source_value') else ''])
        for col in ['exception_no','dataset','source_row','record_key','column_name','source_value','issue_code','recommended_review']:
            w.writerow(['data_quality_exceptions',col,'INTEGER' if col=='exception_no' else 'TEXT','no' if col=='exception_no' else 'yes','yes' if col=='exception_no' else 'no',col,'data_quality_exceptions.csv','Auditable upstream quality issue'])
        for col in ['decision_no','priority','dataset','issue','affected_count','current_treatment','decision_needed']:
            w.writerow(['business_decisions_to_confirm',col,'INTEGER' if col in ('decision_no','priority','affected_count') else 'TEXT','no' if col=='decision_no' else 'yes','yes' if col=='decision_no' else 'no',col,'business_decisions_to_confirm.csv','Requires owner decision'])

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-dir',type=Path,default=DEFAULT_INPUTS)
    parser.add_argument('--database',type=Path,default=DEFAULT_DB)
    args=parser.parse_args()
    inputs=args.input_dir.resolve();db=args.database.resolve()
    db.parent.mkdir(parents=True,exist_ok=True)
    REPORT_DIR.mkdir(exist_ok=True,parents=True);DOC_DIR.mkdir(exist_ok=True,parents=True)
    if db.exists():db.unlink()
    conn=sqlite3.connect(db)
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA user_version=21')
        conn.execute('PRAGMA journal_mode=DELETE')
        with conn:
            create_schema(conn)
            load_references(conn,inputs)
            for ds,file,cols,pk in DATASETS:insert_csv(conn,inputs,ds,file,cols,pk)
            load_support(conn,inputs)
        report=inspect_db(conn)
        conn.execute('ANALYZE')
        conn.commit()
    except Exception:
        conn.close()
        if db.exists():db.unlink()
        raise
    else:
        conn.close()
    report['database_bytes']=db.stat().st_size
    report['database_sha256']=file_hash(db)
    (REPORT_DIR/'validation_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    write_dictionary(DOC_DIR/'data_dictionary.csv')
    print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
