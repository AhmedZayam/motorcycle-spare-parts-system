import sqlite3,unittest,tempfile
from unittest.mock import patch
from pathlib import Path
from app.workspace_ui import catalogue_notice,EMPTY,UNAVAILABLE,read_settings,mask_path,UR
from app.runtime_paths import _validate_clean_template,template_database_path

class DisplayTests(unittest.TestCase):
    def test_inventory_states(self):
        c=sqlite3.connect(':memory:')
        c.execute('create table products(id integer)')
        self.assertEqual(catalogue_notice(c,[]),EMPTY)
        c.execute('insert into products values(1)')
        self.assertEqual(catalogue_notice(c,[]),UNAVAILABLE)
        self.assertFalse(catalogue_notice(c,[1]))
        c.close()

    def test_languages(self):
        for text in UR.values():
            self.assertTrue(mask_path(text,560 if len(text)>55 else 310).is_file())
        self.assertIn(EMPTY,UR)
        self.assertIn(UNAVAILABLE,UR)

    def test_settings(self):
        with tempfile.TemporaryDirectory() as home:
            p=Path(home)/'prefs'
            with patch('app.workspace_ui.PREF',p):
                for val,want in [('bad',(False,100)),('{"urdu":true,"zoom":400}',(True,200)),('{"zoom":0}',(False,75))]:
                    p.write_text(val)
                    self.assertEqual(read_settings(),want)

    def test_template(self):
        _validate_clean_template(template_database_path())
