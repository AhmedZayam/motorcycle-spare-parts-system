"""Regression coverage for repaint caching; no wall-clock assertions."""
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from pathlib import Path
from unittest.mock import patch
from app import workspace_ui as ui


class DisplayPerformanceTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.root.destroy)
        prefs = patch.object(ui, 'PREF', Path(self.temp.name) / 'prefs.json')
        prefs.start()
        self.addCleanup(prefs.stop)
        self.display = ui.Display(self.root)

    def test_prepared_masks_avoid_runtime_shaping(self):
        text = ui.UR['Refresh']
        ui.prepared_mask.cache_clear()
        with patch.object(ui, 'shape_mask', side_effect=AssertionError('unexpected shaping')):
            self.assertIsNotNone(ui.prepared_mask(text, 22, 310))
            self.assertIsNotNone(ui.prepared_mask(text, 27, 310))

    def test_repeated_remap_and_shared_caption_images(self):
        self.display.change(None)
        a = ttk.Button(self.root, text='Refresh')
        b = ttk.Button(self.root, text='Refresh')
        a.pack()
        b.pack()
        self.root.update()
        self.assertIs(a._shaped, b._shaped)
        old = a._shaped
        with patch.object(self.display, 'paint', wraps=self.display.paint) as paint:
            a.pack_forget()
            self.root.update()
            a.pack()
            self.root.update()
            self.assertEqual(paint.call_count, 0)
        a.configure(text='Cancel')
        self.display.update(a)
        self.assertEqual(a.cget('text'), ui.UR['Cancel'])
        self.assertIsNot(a._shaped, old)
        self.display.change(10)
        self.assertEqual(a._rendered_key[1], 24)
        self.display.change(None)
        self.assertEqual(a.cget('text'), 'Cancel')
        self.assertFalse(hasattr(a, '_shaped'))

    def test_tree_headers_not_rewritten_on_remap(self):
        tree = ttk.Treeview(self.root, columns=('x',))
        tree.heading('x', text='Status')
        tree.pack()
        self.root.update()
        self.display.change(None)
        self.assertEqual(tree.heading('x', 'text'), ui.UR['Status'])
        with patch.object(tree, 'heading', wraps=tree.heading) as heading:
            self.display.update(tree)
            self.assertFalse(any('text' in call.kwargs for call in heading.call_args_list))
        self.display.change(None)
        self.assertEqual(tree.heading('x', 'text'), 'Status')

if __name__ == '__main__':
    unittest.main()
