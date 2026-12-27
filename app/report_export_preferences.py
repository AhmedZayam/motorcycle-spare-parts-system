"""Local preferences and safe, investor-aware report export filenames."""
from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata

from .runtime_paths import configuration_directory


def _settings_path() -> Path:
    """Store preferences beside the user's other MSPS application data."""
    return configuration_directory() / 'export_preferences.json'


def _legacy_settings_paths() -> tuple[Path, ...]:
    paths = []
    local = os.environ.get('LOCALAPPDATA')
    roaming = os.environ.get('APPDATA')
    if local:
        paths.append(Path(local) / 'MotorcycleSpareParts' / 'export_preferences.json')
    if roaming:
        paths.append(Path(roaming) / 'MotorcycleSpareParts' / 'export_preferences.json')
    paths.append(Path.home() / '.config' / 'motorcycle-spare-parts' / 'export_preferences.json')
    return tuple(paths)


def last_export_directory() -> str:
    """Return the last successfully used export directory, or Documents/home."""
    for settings_path in (_settings_path(), *_legacy_settings_paths()):
        try:
            settings = json.loads(settings_path.read_text(encoding='utf-8'))
            candidate = Path(str(settings.get('last_export_directory', ''))).expanduser()
            if candidate.is_dir():
                return str(candidate)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    documents = Path.home() / 'Documents'
    return str(documents if documents.is_dir() else Path.home())


def remember_export_directory(saved_file) -> bool:
    """Persist the parent folder after a successful export; failures are non-fatal."""
    try:
        directory = Path(saved_file).expanduser().resolve().parent
        if not directory.is_dir():
            return False
        target = _settings_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.export_preferences_', suffix='.json',
                                         dir=str(target.parent))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'last_export_directory': str(directory)}, stream, indent=2)
                stream.write('\n')
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _slug(value, *, fallback='REPORT', limit=64) -> str:
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    ascii_text = normalized.encode('ascii', 'ignore').decode('ascii')
    cleaned = re.sub(r'[^A-Za-z0-9]+', '_', ascii_text).strip('_')
    return (cleaned[:limit].rstrip('_') or fallback)


def investor_scope_token(filters) -> str:
    """Use investor code and full name for a selected investor, else COLLECTIVE."""
    filters = filters or {}
    if not filters.get('investor_id'):
        return 'COLLECTIVE'
    label = str(filters.get('investor_id_label') or 'INVESTOR')
    # Selector labels include a short opaque ID for duplicate-name disambiguation.
    # It is useful in the UI, but not necessary or desirable in a human filename.
    label = re.sub(r'\s+\[[^]]+\]\s*$', '', label).strip()
    return _slug(label, fallback='INVESTOR', limit=64)


def business_report_filename(report, extension: str, today=None) -> str:
    extension = str(extension).lower()
    if extension not in ('.pdf', '.xlsx'):
        raise ValueError('Report extension must be .pdf or .xlsx.')
    stamp = (today or date.today()).strftime('%Y%m%d')
    title = _slug(getattr(report, 'title', ''), fallback='Business_Report', limit=64)
    scope = investor_scope_token(getattr(report, 'filters', {}))
    return f'Business_Report_{title}_{scope}_{stamp}{extension}'


def collective_report_filename(title: str, extension: str, today=None) -> str:
    extension = str(extension).lower()
    if extension not in ('.pdf', '.xlsx'):
        raise ValueError('Report extension must be .pdf or .xlsx.')
    stamp = (today or date.today()).strftime('%Y%m%d')
    name = _slug(title, fallback='Business_Report', limit=72)
    return f'{name}_COLLECTIVE_{stamp}{extension}'


def investor_scope_text(filters) -> str:
    """Human-readable investor identity for the body of a local business report."""
    filters = filters or {}
    if not filters.get('investor_id'):
        return 'Investor scope: COLLECTIVE'
    label = str(filters.get('investor_id_label') or 'Selected investor')
    label = re.sub(r'\s+\[[^]]+\]\s*$', '', label).strip()
    return 'Investor: ' + label



def expense_report_filename(data, extension: str, today=None) -> str:
    """Default filename for an expense report filtered by ownership scope."""
    extension = str(extension).lower()
    if extension not in ('.pdf', '.xlsx'):
        raise ValueError('Report extension must be .pdf or .xlsx.')
    stamp = (today or date.today()).strftime('%Y%m%d')
    scope = _slug(data.get('owner_token') or data.get('owner_label') or 'ALL_OWNERS',
                  fallback='ALL_OWNERS', limit=64)
    return f'Business_Report_Business_Expenses_{scope}_{stamp}{extension}'

def portal_report_filename(report, extension: str, today=None) -> str:
    """Safe browser-download filename for investor-specific or collective portal reports."""
    extension = str(extension).lower().lstrip('.')
    if extension not in ('pdf', 'xlsx'):
        raise ValueError('Report extension must be pdf or xlsx.')
    stamp = (today or date.today()).strftime('%Y%m%d')
    title = _slug(report.get('title') or 'Investor_Report', fallback='Investor_Report', limit=60)
    if report.get('report') == 'factory':
        scope = 'COLLECTIVE'
    else:
        identity = f"{report.get('investor_code', '')}_{report.get('investor_name', '')}"
        scope = _slug(identity, fallback='INVESTOR', limit=64)
    return f'Investor_{title}_{scope}_{stamp}.{extension}'
