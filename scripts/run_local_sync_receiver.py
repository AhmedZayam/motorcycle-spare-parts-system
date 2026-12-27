"""Run local-only Phase 4.1 test receiver (no Internet exposure)."""
import os
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from app.cloud_receiver import run_local_receiver

if __name__=='__main__':
    token=os.environ.get('MSPS_SYNC_TOKEN','')
    if len(token)<32:
        raise SystemExit('Set a random MSPS_SYNC_TOKEN (at least 32 chars) before starting the test receiver.')
    port=int(os.environ.get('MSPS_SYNC_PORT','8765'))
    if not 1024<=port<=65535:raise SystemExit('Invalid local test receiver port.')
    run_local_receiver(ROOT/'cloud_test'/'receiver.db',token,port)
