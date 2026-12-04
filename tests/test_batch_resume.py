import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mutagen.id3 import ID3, TCON
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from batch_session import BatchOptions, BatchSession
from gui import DISCOGS_AUTH_STATUS, MainWindow
from style import process_file_rating
from web_requests import WebRequests


class BatchResumeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        load_token = patch("gui.load_discogs_token", return_value="")
        save_token = patch("gui.save_discogs_token", return_value=True)
        self.load_token = load_token.start()
        self.save_token = save_token.start()
        self.addCleanup(save_token.stop)
        self.addCleanup(load_token.stop)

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

    def test_discogs_401_pauses_before_advancing(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "session.json"
            tracks = [Path(directory) / f"Artiste - Piste {index}.mp3" for index in range(2)]
            for path in tracks:
                ID3().save(path)
            window = MainWindow(state)
            window.discogs_token = "jeton-refuse-test"
            window.add_files([str(path) for path in tracks])
            window.cover_check.setChecked(False)
            window.rating_check.setChecked(False)
            with patch("web_requests.requests.get", return_value=Mock(status_code=401)) as get:
                window.start_btn.click()
                self.wait_until(lambda: window.thread is None)
                get.assert_called_once()
            saved = BatchSession.load(state)
            self.assertEqual(saved.next_index, 0)
            self.assertEqual(saved.statuses[0][0], DISCOGS_AUTH_STATUS)
            self.assertEqual(saved.statuses[1][0], "En attente")
            self.assertIn("Discogs a refusé le jeton", window.log_console.toPlainText())
            self.assertTrue(window.discogs_token_btn.isEnabled())
            self.assertTrue(window.pause_btn.isEnabled())
            window.close()

    def test_resuming_retries_old_auth_rows_before_the_remaining_files(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "session.json"
            files = []
            for title in ("Terminé", "Authentification", "Suivant"):
                path = Path(directory) / f"Artiste - {title}.mp3"
                tags = ID3()
                tags.add(TCON(text=["Pop"]))
                tags.save(path)
                files.append((str(path), "Artiste", title))
            options = BatchOptions(1, False, False, True, False, False, False)
            session = BatchSession.create(files, options)
            session.next_index = 2
            session.statuses[0][0] = "✓ Déjà renseigné"
            session.statuses[1][0] = DISCOGS_AUTH_STATUS
            session.totals = (0, 0, 0, 0, 0, 1)
            session.save(state)

            window = MainWindow(state)
            window.discogs_token = ""
            with patch("web_requests.requests.get") as get:
                window.pause_btn.click()
                self.wait_until(lambda: window.thread is None)
                get.assert_not_called()
            self.assertEqual(window.session.next_index, 2)
            self.assertEqual(window.session.statuses[1][0], DISCOGS_AUTH_STATUS)

            window.discogs_token = "jeton-de-test"
            with patch("style.get_discogs_genre_and_style", return_value=("Pop", "Punk")) as lookup:
                window.pause_btn.click()
                self.wait_until(lambda: window.thread is None)
            self.assertEqual([call.args[1] for call in lookup.call_args_list], ["Authentification", "Suivant"])
            self.assertFalse(state.exists())
            self.assertEqual(str(ID3(files[0][0])["TCON"]), "Pop")
            self.assertEqual([str(ID3(path)["TCON"]) for path, _, _ in files[1:]], ["Pop (Punk)"] * 2)
            self.assertIn("Reprise Discogs 1/1", window.log_console.toPlainText())
            self.assertNotIn("Discogs à réessayer", window.log_console.toPlainText())
            window.close()

    def test_entering_a_token_checks_it_without_resuming_the_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "session.json"
            path = Path(directory) / "Artiste - Piste.mp3"
            ID3().save(path)
            session = BatchSession.create(
                [(str(path), "Artiste", "Piste")],
                BatchOptions(1, False, True, True, False, False, False),
            )
            session.save(state)
            window = MainWindow(state)
            result = Mock(status_code=200)
            result.json.return_value = {"results": []}
            with patch("gui.QInputDialog.getText", return_value=(" jeton-de-test ", True)), \
                    patch("web_requests.requests.get", return_value=result) as get:
                window.discogs_token_btn.click()
                self.wait_until(lambda: window.token_check is None)
            get.assert_called_once()
            self.assertIn("Jeton Discogs validé", window.log_console.toPlainText())
            self.save_token.assert_called_once_with("jeton-de-test")
            self.assertTrue(window.pause_btn.isEnabled())
            self.assertEqual(window.session.next_index, 0)
            self.assertNotIn("TCON", ID3(path))
            self.assertNotIn("jeton-de-test", state.read_text(encoding="utf-8"))
            window.close()
            self.load_token.return_value = "jeton-de-test"
            restored = MainWindow(state)
            self.assertEqual(restored.discogs_token, "jeton-de-test")
            restored.close()

    def test_refused_token_does_not_replace_the_saved_token(self):
        with tempfile.TemporaryDirectory() as directory:
            self.load_token.return_value = "ancien-jeton-de-test"
            window = MainWindow(Path(directory) / "session.json")
            with patch("gui.QInputDialog.getText", return_value=("jeton-refuse-test", True)), \
                    patch("web_requests.requests.get", return_value=Mock(status_code=401)):
                window.discogs_token_btn.click()
                self.wait_until(lambda: window.token_check is None)
            self.save_token.assert_not_called()
            self.assertEqual(window.discogs_token, "ancien-jeton-de-test")
            window.close()

    def test_timeout_can_be_changed_while_paused_and_is_used_after_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "session.json"
            path = Path(directory) / "Artiste - Piste {1}.mp3"
            ID3().save(path)
            session = BatchSession.create(
                [(str(path), "Artiste", "Piste")],
                BatchOptions(7, False, False, False, False, True, False),
            )
            session.save(state)

            window = MainWindow(state)
            self.assertTrue(window.timeout_slider.isEnabled())
            self.assertFalse(window.rating_check.isEnabled())
            QTest.keyClick(window.timeout_slider, Qt.Key_Left)
            self.assertEqual(window.timeout_label.text(), "6 s")
            self.assertTrue(window.close())
            self.assertEqual(BatchSession.load(state).options.timeout, 6)

            restored = MainWindow(state)
            self.assertEqual(restored.timeout_slider.value(), 6)
            with patch("gui.WebRequests", wraps=WebRequests) as web:
                restored.pause_btn.click()
                self.assertFalse(restored.timeout_slider.isEnabled())
                self.wait_until(lambda: restored.thread is None)
            self.assertEqual(web.call_args.args[0], 6)
            self.assertTrue(ID3(path).getall("POPM"))
            restored.close()

    def test_table_scrolls_to_an_older_discogs_retry_without_moving_the_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "session.json"
            files = [(str(root / f"Piste {index}.mp3"), "Artiste", f"Piste {index}") for index in range(80)]
            retry_row = 24
            ID3().save(files[retry_row][0])
            session = BatchSession.create(
                files, BatchOptions(1, False, True, True, False, False, False),
            )
            session.next_index = 64
            session.statuses[retry_row][0] = DISCOGS_AUTH_STATUS
            session.save(state)

            window = MainWindow(state)
            window.discogs_token = ""
            window.show()
            table = window.table

            def retry_in_view():
                return 0 <= table.rowViewportPosition(retry_row) < table.viewport().height()

            try:
                self.wait_until(retry_in_view)
                self.assertEqual(window.progress_bar.value(), 64)
                table.verticalScrollBar().setValue(0)
                self.assertFalse(retry_in_view())
                window.pause_btn.click()
                self.wait_until(lambda: window.thread is None)
                self.assertTrue(retry_in_view())
                self.assertEqual(window.progress_bar.value(), 64)
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
