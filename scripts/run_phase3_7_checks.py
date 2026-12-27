"""Run each independent test module to avoid one monolithic timeout on Windows.
Usage: python scripts/run_phase3_7_checks.py
"""
from pathlib import Path
import subprocess
import sys

root=Path(__file__).resolve().parents[1]
modules=sorted('tests.'+p.stem for p in (root/'tests').glob('test_*.py'))
fail=[];count=0
for name in modules:
    print('RUNNING',name,flush=True)
    cmd=[sys.executable,'-m','unittest',name,'-q']
    try:
        r=subprocess.run(cmd,cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                         text=True,timeout=300)
    except subprocess.TimeoutExpired:
        print('TIMEOUT:',name,flush=True)
        fail.append(name);continue
    output=r.stdout or ''
    print(output[-1400:],flush=True)
    if r.returncode:
        fail.append(name)
    else:
        import re
        matched=re.search(r'Ran (\d+) tests?',output)
        if matched:count+=int(matched.group(1))
print('TOTAL',count,'FAILED',len(fail),'EXIT',int(bool(fail)),flush=True)
if fail: print('FAILED MODULES:',', '.join(fail),flush=True)
sys.exit(bool(fail))
