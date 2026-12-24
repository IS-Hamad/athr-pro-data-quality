#!/usr/bin/env python3
"""Independent ATHR Phase 3 acceptance verification; fails closed on drift."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
KEYS = {
    'hr_employees': 'Emp No',
    'pmo_projects': 'Project Code',
    'jira_tasks': 'Issue Key',
    'erp_timesheets': 'Entry ID',
    'servicedesk_incidents': 'Ticket',
}
COUNTS = {'hr_employees': 520, 'pmo_projects': 320, 'jira_tasks': 119994,
          'erp_timesheets': 142587, 'servicedesk_incidents': 30007}

def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def verify_inputs(raw_dir):
    errors=[]
    with (ROOT/'source_manifest.csv').open(encoding='utf-8-sig',newline='') as fh:
        rows=list(csv.DictReader(fh))
    for row in rows:
        p=raw_dir/row['File']
        if not p.is_file():
            errors.append(f'MISSING SOURCE: {p.name}'); continue
        if int(row['Bytes'])!=p.stat().st_size or sha256(p)!=row['SHA256']:
            errors.append(f'SOURCE CHANGED: {p.name}')
    if len(rows)!=5:
        errors.append(f'EXPECTED 5 sources, got {len(rows)}')
    return errors

def verify_results(results, check_hashes=True):
    errors=[]; details={}
    manifest=json.loads((ROOT/'baseline_hashes.json').read_text(encoding='utf-8'))
    for rel,expected in manifest['artifact_sha256'].items():
        p=results/rel
        if not p.is_file():
            errors.append(f'MISSING OUTPUT: {rel}')
        elif check_hashes and sha256(p)!=expected:
            errors.append(f'BASELINE HASH MISMATCH: {rel}')
    tables={}
    for name,key in KEYS.items():
        p=results/'cleaned_data'/f'{name}_CLEANED.csv'
        if not p.exists(): continue
        df=pd.read_csv(p,dtype='string',encoding='utf-8-sig',low_memory=False)
        tables[name]=df
        details[name]={'rows':len(df),'columns':len(df.columns),'missing_primary_keys':int(df[key].isna().sum()),
                       'duplicate_primary_keys':int(df[key].duplicated().sum())}
        if len(df)!=COUNTS[name]: errors.append(f'{name}: row count drift {len(df)} != {COUNTS[name]}')
        if df[key].isna().any() or df[key].duplicated().any(): errors.append(f'{name}: invalid primary key')
        if 'Quality Flags' not in df.columns: errors.append(f'{name}: missing Quality Flags')
    if len(tables)==5:
        hr=tables['hr_employees'];pmo=tables['pmo_projects'];jira=tables['jira_tasks'];ts=tables['erp_timesheets'];inc=tables['servicedesk_incidents']
        checks=[('pmo PM',pmo,'PM Emp No',hr,'Emp No'),('jira project',jira,'Project Key',pmo,'Project Code'),
                ('jira employee',jira,'Assignee ID',hr,'Emp No'),('timesheet project',ts,'Project',pmo,'Project Code'),
                ('timesheet task',ts,'Task Ref',jira,'Issue Key'),('incident project',inc,'Project',pmo,'Project Code')]
        for label,df,col,ref,rcol in checks:
            bad=df[col].notna() & ~df[col].isin(set(ref[rcol].dropna()))
            if bad.any(): errors.append(f'BROKEN RELATIONSHIP {label}: {int(bad.sum())} rows')
        badworkers=ts['Employee'].notna() & ~ts['Employee'].isin(set(hr['Emp No'].dropna()))
        details['unmatched_workers']={'rows':int(badworkers.sum()),'distinct_ids':int(ts.loc[badworkers,'Employee'].nunique())}
        if int(badworkers.sum())!=364 or int(ts.loc[badworkers,'Employee'].nunique())!=311:
            errors.append('Unexpected drift in documented external/unmatched worker references')
        hrs=pd.to_numeric(ts['Hours'],errors='coerce')
        original_hours=pd.to_numeric(ts['Hours Parsed (Review Only)'],errors='coerce')
        detail={'negative':int((original_hours<0).sum()), 'above_24':int((original_hours>24).sum()),
                'valid_analytical_range':bool(hrs.dropna().between(0,24).all()),
                'out_of_range_held_out':bool(hrs[(original_hours<0)|(original_hours>24)].isna().all())}
        details['timesheet_hours']=detail
        if detail['negative']!=750 or detail['above_24']!=252 or not detail['valid_analytical_range'] or not detail['out_of_range_held_out']:
            errors.append('Timesheet hours handling does not match approved conservative policy')
        if int((inc['Resolution Hours Parsed'].astype('float64')<0).sum())!=94:
            errors.append('Service desk negative resolution hours changed')
    hist=results/'history'/'jira_issue_version_history.csv'
    if hist.is_file():
        with hist.open(encoding='utf-8-sig',newline='') as f:
            n=sum(1 for _ in f)-1
        details['jira_history_rows']=n
        if n!=1781: errors.append('Jira history count changed')
    else: errors.append('Missing Jira historical versions')
    exceptions=results/'quality_reports'/'data_quality_exceptions.csv'
    if exceptions.is_file():
        with exceptions.open(encoding='utf-8-sig',newline='') as f:
            n=sum(1 for _ in f)-1
        details['exceptions_rows']=n
    result={'status':'PASS' if not errors else 'FAIL', 'checked_at_utc':datetime.now(timezone.utc).isoformat(),
            'reference':'Stage 2 approved clean files + original quality reports (SHA256)',
            'source_rows_expected':293428,'details':details,'errors':errors,
            'checked_baseline_hashes':check_hashes,
            'baseline_artifacts_checked':len(manifest['artifact_sha256'])}
    return result

def main():
    ap=argparse.ArgumentParser(description='Verify raw data, clean outputs and all quality reports.')
    ap.add_argument('--raw-dir',type=Path,default=ROOT/'raw_data')
    ap.add_argument('--results-dir',type=Path,default=ROOT/'verified_outputs')
    ap.add_argument('--no-hash-check',action='store_true',help='Structural validation only; permits approved future data revisions')
    ap.add_argument('--report',type=Path)
    args=ap.parse_args()
    out=verify_results(args.results_dir.resolve(),not args.no_hash_check)
    out['errors'][:0]=verify_inputs(args.raw_dir.resolve())
    if out['errors']:out['status']='FAIL'
    payload=json.dumps(out,indent=2,ensure_ascii=False)
    print(payload)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(payload+'\n',encoding='utf-8')
    raise SystemExit(0 if out['status']=='PASS' else 1)
if __name__=='__main__':main()
