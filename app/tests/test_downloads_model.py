import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication
from mcdm.models import DownloadItem
from mcdm.ui.main_window import DownloadsModel


class Store(QObject):
    changed = Signal()

    def __init__(self, items):
        super().__init__()
        self.items = items
        self.disk = SimpleNamespace(paused=False)

    def get(self, id_):
        raise AssertionError("the model must not search the whole list for every cell")


class DownloadsModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.items = [DownloadItem(f"https://example.com/{n}", f"f{n}.bin", "/tmp",
                                   state="downloading" if n == 1 else "completed") for n in range(300)]
        self.store = Store(self.items)
        self.shown = True
        self.model = DownloadsModel(self.store, visible=lambda: self.shown)
        self.rows = []
        self.model.dataChanged.connect(lambda first, last: self.rows.append((first.row(), last.row())))
        self.store.changed.emit()   # the first visible tick paints every row once
        self.rows.clear()

    def test_only_rows_whose_values_changed_are_repainted(self):
        self.items[1].receivedBytes = 1024
        self.store.changed.emit()
        self.assertEqual(self.rows, [(1, 1)])
        self.store.changed.emit()   # nothing new: nothing repainted
        self.assertEqual(self.rows, [(1, 1)])

    def test_nothing_is_repainted_while_hidden_and_the_change_shows_after(self):
        self.shown = False
        self.items[1].receivedBytes = 2048
        self.store.changed.emit()
        self.assertEqual(self.rows, [])
        self.shown = True
        self.store.changed.emit()
        self.assertEqual(self.rows, [(1, 1)])

    def test_cells_find_their_item_without_searching_the_list(self):
        self.assertIn("f299.bin", self.model.data(self.model.index(299, 0)))   # Store.get would raise

    def test_added_or_removed_rows_reset_the_model(self):
        resets = []
        self.model.modelReset.connect(lambda: resets.append(1))
        self.items.insert(0, DownloadItem("https://example.com/new", "new.bin", "/tmp"))
        self.store.changed.emit()
        self.assertEqual((resets, self.model.rowCount()), ([1], 301))
        self.assertIn("new.bin", self.model.data(self.model.index(0, 0)))


if __name__ == "__main__":
    unittest.main()
