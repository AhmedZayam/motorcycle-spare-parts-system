"""Run Phase 4.1 full regression suite in isolated subprocess groups."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
MODULES=sorted('tests.'+p.stem for p in (ROOT/'tests').glob('test_*.py'))


def check(name):
    try:
        result=subprocess.run([sys.executable,'-W','ignore::ResourceWarning','-m','unittest',name,'-q'],
                              cwd=ROOT,capture_output=True,text=True,timeout=120)
    except subprocess.TimeoutExpired:
        return name,False,0,'TIMEOUT 120s'
    output=(result.stdout or '')+(result.stderr or '')
    m=re.search(r'Ran (\d+) tests?',output)
    success=result.returncode==0 and m is not None and 'FAILED' not in output
    return name,success,int(m.group(1)) if m else 0,output[-1000:]


def main():
    results=[]
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(check,m) for m in MODULES]
        for future in as_completed(futures):
            name,success,count,output=future.result()
            results.append((name,success,count))
            print(('PASS' if success else 'FAIL')+' '+name+f' ({count} tests)',flush=True)
            if not success:print(output,flush=True)
    total=sum(n for _,ok,n in results if ok)
    failures=[name for name,ok,n in results if not ok]
    print(f'PHASE 4.1 REGRESSION: TOTAL {total} FAILED {len(failures)} EXIT {int(bool(failures))}',flush=True)
    if failures:print('FAILED GROUPS: '+', '.join(failures))
    return int(bool(failures))

if __name__=='__main__':sys.exit(main())
