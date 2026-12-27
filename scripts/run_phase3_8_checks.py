"""Run all unit-test groups independently, reporting actual counts and failures."""
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
modules=sorted('tests.'+p.stem for p in (ROOT/'tests').glob('test_*.py'))
failed=[];total=0
for name in modules:
    print('RUNNING',name,flush=True)
    try:
        run=subprocess.run([sys.executable,'-m','unittest',name,'-q'],cwd=ROOT,
                           capture_output=True,text=True,timeout=90)
    except subprocess.TimeoutExpired:
        print('TIMEOUT:',name,flush=True)
        failed.append(name)
        continue
    output=(run.stdout or '')+(run.stderr or '')
    print(output[-800:],flush=True)
    match=re.search(r'Ran (\d+) tests?',output)
    if run.returncode == 0 and match:
        total+=int(match.group(1))
    else:
        failed.append(name)
print('TOTAL',total,'FAILED',len(failed),'EXIT',int(bool(failed)),flush=True)
if failed:print('FAILED GROUPS:', ', '.join(failed),flush=True)
sys.exit(bool(failed))
