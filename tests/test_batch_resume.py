import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import ID3
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui import MainWindow
from style import process_file_rating


class BatchResumeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def wait_until(self, predicate):
        for _ in range(500):
            if predicate():
                return
            QTest.qWait(10)
        self.fail("Le traitement ne s’est pas stabilisé dans le délai prévu.")

    def test_paused_batch_restores_pending_discogs_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_path = root / "session.json"
            files = [root / f"Artiste - Piste {index} {{1}}.mp3" for index in range(4)]
            for path in files:
                ID3().save(path)

            first_candidate_started = threading.Event()
            release_candidate = threading.Event()
            lookups = []

            def lookup(artist, title, _delay, *, web):
                lookups.append((artist, title))
                if title == "Référence":
                    return "Rock", "Indie Rock"
                if title.startswith("Piste 1 "):
                    first_candidate_started.set()
                    release_candidate.wait(5)
                return None, "Un style sans genre"

            window = MainWindow(session_path)
            window.add_files([str(path) for path in files])
            window.table.item(0, 2).setText("Référence")
            window.cover_check.setChecked(False)
            window.force_tags_check.setChecked(True)
            window.timeout_slider.setValue(1)

            with patch("style.get_discogs_genre_and_style", side_effect=lookup):
                window.start_btn.click()
                try:
                    self.wait_until(first_candidate_started.is_set)
                    window.pause_btn.click()
                finally:
                    release_candidate.set()
                    self.wait_until(lambda: window.thread is None)

                self.assertEqual(window.pause_btn.text(), "REPRENDRE")
                self.assertEqual(window.progress_bar.value(), 2)
                self.assertEqual(window.table.item(1, 3).text(), "⌛ En attente de validation")
                self.assertNotIn("TCON", ID3(files[1]))
                self.assertTrue(ID3(files[1]).getall("POPM"))
                self.assertTrue(window.close())
                self.assertTrue(session_path.is_file())

                restored = MainWindow(session_path)
                self.assertEqual(restored.progress_bar.value(), 2)
                self.assertEqual(restored.files_to_process, [str(path) for path in files])
                self.assertEqual(restored.table.item(0, 2).text(), "Référence")
                self.assertEqual(restored.table.item(1, 3).text(), "⌛ En attente de validation")
                self.assertFalse(restored.cover_check.isChecked())
                self.assertTrue(restored.force_tags_check.isChecked())
                self.assertEqual(restored.timeout_slider.value(), 1)
                self.assertEqual(len(lookups), 2)

                restored.pause_btn.click()
                self.wait_until(lambda: restored.thread is None)
                self.assertIsNone(restored.session)
                self.assertEqual(restored.progress_bar.value(), 4)
                self.assertFalse(session_path.exists())
                self.assertEqual([title for _, title in lookups], [
                    "Référence", "Piste 1 {1}", "Piste 2 {1}", "Piste 3 {1}", "Référence",
                ])
                self.assertEqual(str(ID3(files[0])["TCON"]), "Rock (Indie Rock)")
                for path in files[1:]:
                    tags = ID3(path)
                    self.assertEqual(str(tags["TCON"]), "***")
                    self.assertNotIn("TIT1", tags)
                    self.assertTrue(tags.getall("POPM"))
                self.assertIn("4 notation(s)", restored.log_console.toPlainText())
                restored.close()

    def test_closing_during_processing_saves_a_resumable_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_path = root / "session.json"
            files = [root / f"Artiste - Piste {index} {{1}}.mp3" for index in range(2)]
            for path in files:
                ID3().save(path)

            first_rating_started = threading.Event()
            release_rating = threading.Event()

            def rate(file_path):
                first_rating_started.set()
                release_rating.wait(5)
                return process_file_rating(file_path)

            window = MainWindow(session_path)
            window.add_files([str(path) for path in files])
            window.genre_check.setChecked(False)
            window.style_check.setChecked(False)
            window.cover_check.setChecked(False)
            window.show()

            with patch("gui.process_file_rating", side_effect=rate):
                window.start_btn.click()
                try:
                    self.wait_until(first_rating_started.is_set)
                    self.assertFalse(window.close())
                finally:
                    release_rating.set()
                    self.wait_until(lambda: window.thread is None)

            self.assertFalse(window.isVisible())
            self.assertTrue(ID3(files[0]).getall("POPM"))
            self.assertFalse(ID3(files[1]).getall("POPM"))
            restored = MainWindow(session_path)
            self.assertEqual(restored.progress_bar.value(), 1)
            self.assertTrue(restored.pause_btn.isEnabled())
            restored.stop_btn.click()
            self.assertFalse(session_path.exists())
            self.assertIsNone(restored.session)
            restored.close()


if __name__ == "__main__":
    unittest.main()
