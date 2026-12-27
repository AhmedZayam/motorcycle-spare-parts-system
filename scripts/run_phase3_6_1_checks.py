"""Test automation for build verification. Run each legacy test module independently
so older SQLite test fixtures do not accumulate unclosed handles in one process."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
modules=sorted('tests.'+p.stem for p in (ROOT/'tests').glob('test_*.py'))
def run(module):
    started=time.monotonic()
    proc=subprocess.run([sys.executable,'-m','unittest',module,'-q'],cwd=ROOT,
                        capture_output=True,text=True,timeout=120)
    summary=proc.stderr + '\n' + proc.stdout
    count=re.search(r'Ran\s+(\d+)\s+tests?',summary)
    success=proc.returncode==0 and '\nOK' in summary
    return module,proc.returncode,int(count.group(1)) if count else 0, success, round(time.monotonic()-started,1),summary[-1400:]

print('MODULES',len(modules),flush=True)
if len(modules)<20:
    raise SystemExit('Expected at least 20 test modules under the project tests folder. No tests skipped.')
results=[]
with ThreadPoolExecutor(max_workers=8) as executor:
    tasks={executor.submit(run,mod):mod for mod in modules}
    for fut in as_completed(tasks):
        try:r=fut.result()
        except Exception as exc:r=(tasks[fut],1,0,False,0,str(exc))
        results.append(r)
        print(f'{r[0]} | exit={r[1]} | tests={r[2]} | pass={r[3]} | seconds={r[4]}',flush=True)
        if not r[3]:print('FAILED DETAIL:',r[5],flush=True)
total=sum(r[2] for r in results)
passed=all(r[3] for r in results) and total>=258
print('TOTAL',total,'EXIT',0 if passed else 1,flush=True)
sys.exit(0 if passed else 1)
