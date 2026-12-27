"""Launch Collective Edition against the disposable Phase 5D import-test DB only."""
from pathlib import Path

import app.collective_desktop as desktop
from app.collective_inventory import connect_collective

ROOT = Path(__file__).resolve().parents[1]
POINTER = ROOT / 'database' / 'phase5d_import_test_database.txt'


def _test_database_path() -> Path:
    if not POINTER.is_file():
        raise SystemExit('Phase 5D test database pointer missing. Run Prepare_Phase5D_Import_Test.ps1 first.')
    name = POINTER.read_text(encoding='ascii').strip()
    if not name.startswith('shop_collective_import_test_v204_') or not name.endswith('.db') or Path(name).name != name:
        raise SystemExit('Phase 5D test database pointer is invalid. Stop.')
    path = ROOT / 'database' / name
    if not path.is_file():
        raise SystemExit(f'Disposable Phase 5D import-test database not found: {path}')
    return path


def _connect_import_test_database():
    return connect_collective(_test_database_path())


desktop.connect_collective = _connect_import_test_database


if __name__ == '__main__':
    test_database = _test_database_path()
    print(f'Launching Collective Edition import-test database: {test_database}')
    desktop.main()
