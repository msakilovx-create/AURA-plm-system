import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock,patch
from aura.documents_ui import DocumentPanel
from aura.model import new_assembly


class LazyDocumentTests(unittest.TestCase):
    def test_hidden_scheme_waits_for_selection_and_reuses_layout(self):
        try:root=tk.Tk()
        except tk.TclError as exc:self.skipTest(str(exc))
        root.withdraw()
        try:
            notebook=ttk.Notebook(root);notebook.pack()
            ordinary=ttk.Frame(notebook);notebook.add(ordinary,text='Properties')
            app=Mock();app.root=root
            panel=DocumentPanel(notebook,app,'scheme');notebook.add(panel,text='Diagram')
            with patch('aura.documents_ui.scheme_pages',return_value=[]) as generate:
                for _ in range(50):panel.set_node('assembly',new_assembly())
                generate.assert_not_called()
                notebook.select(panel);root.update()
                self.assertEqual(generate.call_count,1)
                notebook.select(ordinary);root.update()
                notebook.select(panel);root.update()
                self.assertEqual(generate.call_count,1)
                notebook.select(ordinary);root.update()
                panel.set_node('assembly',new_assembly())
                notebook.select(panel);root.update()
                self.assertEqual(generate.call_count,2)
        finally:root.destroy()


if __name__=='__main__':unittest.main()
