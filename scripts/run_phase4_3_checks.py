"""Phase 4.3 regression checks in isolated Python processes for Windows safety."""
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
MODULES=sorted('tests.'+p.stem for p in (ROOT/'tests').glob('test_*.py'))


def check(name):
    try:
        run=subprocess.run([sys.executable,'-W','ignore::ResourceWarning','-m','unittest',name,'-q'],
                           cwd=ROOT,capture_output=True,text=True,timeout=150)
    except subprocess.TimeoutExpired:
        return name,False,0,'TIMEOUT 150s'
    output=(run.stdout or '')+(run.stderr or '')
    match=re.search(r'Ran (\d+) tests?',output)
    ok=run.returncode==0 and match is not None and 'FAILED' not in output
    return name,ok,int(match.group(1)) if match else 0,output[-1400:]


def main():
    results=[]
    # Slow backup crypto tests and PBKDF2 password tests run independently;
    # avoid I/O/CPU contention with the legacy high-parallelism suite.
    heavy={'tests.test_phase3_8_backups','tests.test_phase4_2_investor_auth','tests.test_phase4_3_investor_portal'}
    for name in sorted(heavy):
        _,ok,count,output=check(name)
        results.append((name,ok,count))
        print(('PASS' if ok else 'FAIL')+' '+name+f' ({count} tests)',flush=True)
        if not ok:print(output,flush=True)
    with ThreadPoolExecutor(max_workers=2) as executor:
        for done in as_completed([executor.submit(check,name) for name in MODULES if name not in heavy]):
            name,ok,count,output=done.result()
            results.append((name,ok,count))
            print(('PASS' if ok else 'FAIL')+' '+name+f' ({count} tests)',flush=True)
            if not ok:print(output,flush=True)
    failed=[name for name,ok,_ in results if not ok]
    total=sum(n for _,ok,n in results if ok)
    print(f'PHASE 4.3 REGRESSION: TOTAL {total} FAILED {len(failed)} EXIT {int(bool(failed))}',flush=True)
    if failed:print('FAILED GROUPS: '+', '.join(failed))
    return int(bool(failed))

if __name__=='__main__':sys.exit(main())
