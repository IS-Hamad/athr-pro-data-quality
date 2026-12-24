#!/usr/bin/env python3
"""Safe one-command rebuild; never modifies Stage 2 database or original sources."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parent

def call(command, env=None):
    print('RUN:', ' '.join(map(str,command)),flush=True)
    subprocess.run(command,check=True,cwd=ROOT,env=env)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,default=ROOT/'local_run_stage3',help='Output folder (must not already exist)')
    parser.add_argument('--raw-dir',type=Path,default=ROOT/'raw_data')
    args=parser.parse_args()
    destination=args.output.expanduser().resolve()
    raw=args.raw_dir.expanduser().resolve()
    if destination.exists():
        raise SystemExit(f'SAFETY: {destination} already exists. Choose --output /different/new/folder')
    if not raw.is_dir():raise SystemExit('Missing raw CSV input folder')
    call([sys.executable,'-m','unittest','discover','-s','tests','-v'])
    from src.validate_stage3 import verify_inputs,verify_results
    source_errors=verify_inputs(raw)
    if source_errors:raise SystemExit('STOP: source check failed: '+'; '.join(source_errors))
    start=time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='athr_stage3_',dir=ROOT) as temp:
        working=Path(temp)/'results'
        env=os.environ.copy()
        env['ATHR_RAW_DIR']=str(raw)
        env['ATHR_OUTPUT_DIR']=str(working)
        call([sys.executable,'-u',str(ROOT/'src'/'cleaning_pipeline_v3.py')],env=env)
        result=verify_results(working,check_hashes=True)
        result['source_errors']=verify_inputs(raw)
        result['pipeline_seconds']=round(time.perf_counter()-start,2)
        if result['errors'] or result['source_errors']:
            print(json.dumps(result,ensure_ascii=False,indent=2))
            raise SystemExit('STOP: acceptance tests failed; existing files unchanged')
        (working/'STAGE3_ACCEPTANCE_REPORT.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        shutil.move(str(working),str(destination))
        print(f'PASS: Stage 3 complete in {result["pipeline_seconds"]}s. Outputs: {destination}',flush=True)

if __name__=='__main__':main()
