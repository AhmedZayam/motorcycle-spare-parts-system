"""Start a separate development copy without touching an installed database."""
from pathlib import Path
from app.runtime_paths import template_database_path,active_collective_database_path,_validate_clean_template
from app.collective_desktop import main
import shutil
if __name__=='__main__':
    target=active_collective_database_path()
    if not target.exists():
        template=template_database_path()
        _validate_clean_template(template)
        with template.open('rb') as src,target.open('xb') as dst:
            shutil.copyfileobj(src,dst)
    main()
