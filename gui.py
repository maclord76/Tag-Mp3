import os
import sys
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths, QTimer, Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QCheckBox, QInputDialog, QLineEdit,
    QSlider, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from batch_session import BatchOptions, BatchSession
from discogs_credentials import load_discogs_token, save_discogs_token
from resize_covers import process_file_cover
from style import DiscogsTagBatch, parse_filename, process_file_rating
from web_requests import DiscogsAuthenticationError, DiscogsLookupError, WebRequests, verify_discogs_token


DISCOGS_AUTH_STATUS = "⚠ Authentification Discogs"


def discogs_retry_rows(session):
    return (
        index for index in range(session.next_index)
        if session.statuses[index][0] == DISCOGS_AUTH_STATUS
    )


class DiscogsTokenCheck(QThread):
    def __init__(self, token):
        super().__init__()
        self.token = token
        self.message = ""
        self.valid = False

    def run(self):
        try:
            verify_discogs_token(self.token)
        except DiscogsLookupError as exc:
            self.message = str(exc)
        else:
            self.valid = True
            self.message = "Jeton Discogs validé par une recherche de test."


def resource_path(relative_path):
    """Retourne le chemin des ressources, en développement ou avec PyInstaller."""
    return os.path.join(getattr(sys, "_MEIPASS", os.path.abspath(".")), relative_path)


class TaggerThread(QThread):
    progress = Signal(int, str, str, str)
    file_started = Signal(int)
    file_finished = Signal(int)
    log = Signal(str)

    def __init__(self, session, discogs_token=None):
        super().__init__()
        self.session = session
        self.discogs_token = discogs_token

    def update_status(self, index, genre="", cover="", rating=""):
        for column, status in enumerate((genre, cover, rating)):
            if status:
                self.session.statuses[index][column] = status
        self.progress.emit(index, genre, cover, rating)

    def run(self):
        session = self.session
        files = session.files
        options = session.options
        saved_count, genre_count, cover_count, rating_count, not_found_count, discogs_interrupted_count = session.totals
        web = WebRequests(options.timeout, discogs_token=self.discogs_token, resumed=session.next_index > 0)
        auth_reported = False
        auth_required = False
        discogs = None
        if options.process_genres or options.process_styles:
            discogs = DiscogsTagBatch(
                files, options.timeout, options.force_tags, options.process_genres, options.process_styles, self.log.emit,
                web=web,
            )
            if session.discogs:
                discogs.restore_state(session.discogs)

        def report_discogs_auth():
            nonlocal auth_reported
            if web.discogs_error and not auth_reported:
                self.log.emit(web.discogs_error)
                auth_reported = True

        def report_discogs(outcomes):
            nonlocal saved_count, genre_count, not_found_count, discogs_interrupted_count
            for outcome in outcomes:
                saved_count += int(outcome.saved)
                genre_count += int(outcome.updated)
                if outcome.error:
                    discogs_interrupted_count += 1
                    status = "⚠ Discogs à réessayer"
                    name = os.path.basename(files[outcome.index][0])
                    self.log.emit(f"  → {name} : {outcome.error}. Genre et style conservés.")
                elif outcome.missing:
                    not_found_count += 1
                    status = "⚠ Introuvable"
                elif outcome.saved:
                    status = "✓ Mis à jour"
                elif outcome.searched:
                    status = "✓ Recherche terminée"
                else:
                    status = "✓ Déjà renseigné"
                self.update_status(outcome.index, genre=status)

        def process_discogs(index):
            nonlocal auth_required
            self.update_status(index, genre="⌛ Recherche…")
            try:
                outcomes = discogs.process(index)
                if outcomes:
                    report_discogs(outcomes)
                else:
                    self.update_status(index, genre="⌛ En attente de validation")
            except DiscogsAuthenticationError:
                auth_required = True
                self.update_status(index, genre=DISCOGS_AUTH_STATUS)
                report_discogs_auth()
            except Exception as exc:
                report_discogs(discogs.finish(error=str(exc)))
                self.update_status(index, genre="✕ Erreur")
                self.log.emit(f"  → Erreur Discogs : {exc}")

        def finish_file(index):
            session.next_index = index + 1
            self.file_finished.emit(session.next_index)

        if discogs:
            retries = list(discogs_retry_rows(session))
            for position, index in enumerate(retries, start=1):
                if self.isInterruptionRequested():
                    break
                self.file_started.emit(index)
                name = os.path.basename(files[index][0])
                self.log.emit(f"Reprise Discogs {position}/{len(retries)} : {name}")
                process_discogs(index)
                if auth_required:
                    break
                discogs_interrupted_count -= 1

        for index in range(session.next_index, len(files)):
            if self.isInterruptionRequested() or auth_required:
                break
            self.file_started.emit(index)
            file_path, artist, title = files[index]
            self.log.emit(f"Traitement : {os.path.basename(file_path)}")
            if not os.path.isfile(file_path):
                status = "⚠ Fichier introuvable"
                self.update_status(
                    index, status if discogs else "", status if options.process_covers else "",
                    status if options.process_ratings else "",
                )
                self.log.emit("  → Fichier introuvable : traitement ignoré.")
                not_found_count += 1
                finish_file(index)
                continue
            if not artist or not title:
                self.update_status(index, "⚠ À renseigner", "⚠ À renseigner")
                self.log.emit("  → Artiste ou titre manquant : traitement ignoré.")
                not_found_count += 1
                finish_file(index)
                continue

            if discogs:
                process_discogs(index)
                if auth_required:
                    break

            if options.process_covers:
                self.update_status(index, cover="⌛ Recherche…")
                try:
                    result, saved, _ = process_file_cover(
                        file_path, artist, title, options.timeout, options.replace_covers, web=web,
                    )
                    report_discogs_auth()
                    saved_count += int(saved)
                    cover_count += int(result == "added")
                    if result == "added":
                        status = "✓ Ajoutée"
                    elif result == "existing":
                        status = "✓ Déjà présente"
                    elif result == "not_found":
                        status = "⚠ Introuvable"
                        not_found_count += 1
                    else:
                        status = "✕ Erreur"
                    self.update_status(index, cover=status)
                except Exception as exc:
                    self.update_status(index, cover="✕ Erreur")
                    self.log.emit(f"  → Erreur pochette : {exc}")

            if options.process_ratings:
                try:
                    stars, saved = process_file_rating(file_path)
                    saved_count += int(saved)
                    if stars == "error":
                        status = "✕ Erreur"
                    elif stars is None:
                        status = "— Hors plage"
                    else:
                        rating_count += int(saved)
                        status = f"{'✓ ' if saved else '— '}{stars} étoile{'s' if stars > 1 else ''}"
                    self.update_status(index, rating=status)
                except Exception as exc:
                    self.update_status(index, rating="✕ Erreur")
                    self.log.emit(f"  → Erreur notation : {exc}")
            finish_file(index)

        if discogs:
            if session.next_index == len(files):
                report_discogs(discogs.finish())
            session.discogs = discogs.pause_state()
        session.totals = (
            saved_count, genre_count, cover_count, rating_count, not_found_count,
            discogs_interrupted_count,
        )


class DropArea(QLabel):
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__("Déposez ici des MP3 ou des dossiers\n(les sous-dossiers sont inclus)")
        self.setObjectName("dropArea")
        self.setAlignment(Qt.AlignCenter)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            self.setProperty("hover", True)
            self.style().unpolish(self)
            self.style().polish(self)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setProperty("hover", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, event: QDropEvent):
        self.dragLeaveEvent(event)
        self.files_dropped.emit([url.toLocalFile() for url in event.mimeData().urls()])
        event.acceptProposedAction()


class MainWindow(QMainWindow):
    def __init__(self, session_path):
        super().__init__()
        self.setWindowTitle("Tagger")
        self.setMinimumSize(1080, 740)
        self.resize(1200, 800)
        self.session_path = session_path
        self.discogs_token = os.environ.get("DISCOGS_TOKEN", "").strip()
        self.token_check = None
        self.session = None
        self.thread = None
        self.requested_action = None
        self.close_after_processing = False
        self.initial_scroll_row = None
        self.files_to_process = []
        self.init_ui()
        self.load_stylesheet()
        self.restore_session()
        try:
            self.discogs_token = load_discogs_token() or self.discogs_token
        except (OSError, UnicodeError):
            self.log_console.append("Impossible de lire le jeton enregistré dans le Gestionnaire d’identifiants Windows.")

    def load_stylesheet(self):
        try:
            with open(resource_path("styles.qss"), "r", encoding="utf-8") as stylesheet:
                self.setStyleSheet(stylesheet.read())
        except OSError as exc:
            print(f"Impossible de charger le style : {exc}")

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        title = QLabel("Tagger")
        title.setObjectName("headerLabel")
        layout.addWidget(title)
        subtitle = QLabel("Complétez les genres, les styles Discogs et les pochettes de vos MP3.")
        subtitle.setObjectName("subtitleLabel")
        layout.addWidget(subtitle)

        options_group = QGroupBox("OPÉRATIONS À EFFECTUER")
        options_layout = QGridLayout(options_group)
        self.genre_check = QCheckBox("Renseigner le genre via Discogs")
        self.genre_check.setChecked(True)
        self.style_check = QCheckBox("Ajouter le style au genre (ex. Pop (Punk))")
        self.style_check.setToolTip("Le champ Grouper est vidé lors du traitement Discogs.")
        self.style_check.setChecked(True)
        self.cover_check = QCheckBox("Rechercher les pochettes (Apple Music, Discogs, puis MusicBrainz)")
        self.cover_check.setChecked(True)
        self.rating_check = QCheckBox("Mettre à jour la notation selon {n} dans le nom du fichier")
        self.rating_check.setChecked(True)
        self.force_tags_check = QCheckBox("Actualiser le genre et/ou le style déjà renseignés")
        self.replace_cover_check = QCheckBox("Remplacer une pochette déjà intégrée")
        self.task_checkboxes = (
            self.genre_check, self.style_check, self.cover_check, self.rating_check,
            self.force_tags_check, self.replace_cover_check,
        )
        options_layout.addWidget(self.genre_check, 0, 0)
        options_layout.addWidget(self.cover_check, 0, 1)
        options_layout.addWidget(self.style_check, 1, 0)
        options_layout.addWidget(self.replace_cover_check, 1, 1)
        options_layout.addWidget(self.force_tags_check, 2, 0)
        options_layout.addWidget(self.rating_check, 2, 1)
        options_layout.addWidget(QLabel("Délai par site :"), 0, 2)
        self.timeout_slider = QSlider(Qt.Horizontal)
        self.timeout_slider.setAccessibleName("Délai par site")
        self.timeout_slider.setRange(1, 30)
        self.timeout_slider.setValue(2)
        self.timeout_label = QLabel("2 s")
        self.timeout_slider.valueChanged.connect(self.update_timeout)
        options_layout.addWidget(self.timeout_slider, 0, 3)
        options_layout.addWidget(self.timeout_label, 0, 4)
        layout.addWidget(options_group)

        sources = QHBoxLayout()
        self.add_files_btn = QPushButton("AJOUTER DES FICHIERS")
        self.add_files_btn.clicked.connect(self.choose_files)
        self.add_folder_btn = QPushButton("AJOUTER UN DOSSIER")
        self.add_folder_btn.clicked.connect(self.choose_folder)
        self.discogs_token_btn = QPushButton("JETON DISCOGS…")
        self.discogs_token_btn.clicked.connect(self.configure_discogs_token)
        sources.addWidget(self.add_files_btn)
        sources.addWidget(self.add_folder_btn)
        sources.addWidget(self.discogs_token_btn)
        sources.addStretch()
        self.file_count_label = QLabel("Aucun fichier sélectionné")
        self.file_count_label.setObjectName("countLabel")
        sources.addWidget(self.file_count_label)
        layout.addLayout(sources)

        self.drop_area = DropArea()
        self.drop_area.files_dropped.connect(self.add_files)
        layout.addWidget(self.drop_area)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Fichier", "Artiste", "Titre", "Discogs", "Pochette", "Notation"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_edit_triggers = self.table.editTriggers()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        layout.addWidget(self.table, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFormat("%v / %m")
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)
        self.log_console = QTextEdit()
        self.log_console.setObjectName("logConsole")
        self.log_console.setReadOnly(True)
        self.log_console.setMaximumHeight(115)
        self.log_console.setPlaceholderText("Le détail du traitement apparaîtra ici.")
        layout.addWidget(self.log_console)

        actions = QHBoxLayout()
        self.start_btn = QPushButton("LANCER LE TRAITEMENT")
        self.start_btn.setObjectName("startBtn")
        self.start_btn.clicked.connect(self.start_processing)
        self.pause_btn = QPushButton("METTRE EN PAUSE")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self.pause_or_resume)
        self.stop_btn = QPushButton("ARRÊTER")
        self.stop_btn.setObjectName("stopBtn")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_processing)
        self.clear_btn = QPushButton("VIDER LA LISTE")
        self.clear_btn.setObjectName("clearBtn")
        self.clear_btn.clicked.connect(self.clear_list)
        actions.addWidget(self.start_btn)
        actions.addWidget(self.pause_btn)
        actions.addWidget(self.stop_btn)
        actions.addStretch()
        actions.addWidget(self.clear_btn)
        layout.addLayout(actions)

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Sélectionner des MP3", "", "Fichiers MP3 (*.mp3)")
        self.add_files(paths)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Sélectionner un dossier de MP3")
        if path:
            self.add_files([path])

    def add_files(self, paths):
        if self.session is not None:
            return
        for path in paths:
            if os.path.isdir(path):
                for root, _, files in os.walk(path):
                    for filename in sorted(files):
                        if filename.lower().endswith(".mp3"):
                            self._add_file_to_list(os.path.join(root, filename))
            elif path.lower().endswith(".mp3"):
                self._add_file_to_list(path)
        self.update_file_count()

    def _add_file_to_list(self, file_path):
        file_path = os.path.abspath(file_path)
        if file_path in self.files_to_process:
            return
        artist, title = parse_filename(os.path.basename(file_path))
        self.populate_row(file_path, artist, title, ["En attente"] * 3)

    def populate_row(self, file_path, artist, title, statuses):
        row = self.table.rowCount()
        self.table.insertRow(row)
        values = [os.path.basename(file_path), artist or "", title or "", *statuses]
        for column, value in enumerate(values):
            self.table.setItem(row, column, QTableWidgetItem(value))
        self.files_to_process.append(file_path)

    def update_file_count(self):
        count = len(self.files_to_process)
        suffix = "s" if count != 1 else ""
        self.file_count_label.setText(f"{count} fichier{suffix} sélectionné{suffix}")

    def clear_list(self):
        if self.session is not None:
            return
        self.table.setRowCount(0)
        self.files_to_process = []
        self.log_console.clear()
        self.progress_bar.setVisible(False)
        self.update_file_count()

    def selected_tasks(self):
        return [
            (path, self.table.item(row, 1).text().strip(), self.table.item(row, 2).text().strip())
            for row, path in enumerate(self.files_to_process)
        ]

    def update_timeout(self, value):
        self.timeout_label.setText(f"{value} s")
        if self.session is not None and self.thread is None:
            self.session.options = replace(self.session.options, timeout=value)

    def configure_discogs_token(self):
        token, accepted = QInputDialog.getText(
            self, "Jeton Discogs", "Jeton personnel Discogs. Windows le mémorise après validation.",
            QLineEdit.Password, self.discogs_token,
        )
        if not accepted:
            return
        token = token.strip()
        if not token:
            try:
                save_discogs_token("")
            except OSError:
                self.log_console.append("Impossible d’effacer le jeton enregistré dans Windows.")
                return
            self.discogs_token = ""
            self.log_console.append("Jeton Discogs effacé.")
            return
        self.token_check = DiscogsTokenCheck(token)
        self.token_check.finished.connect(self.discogs_token_checked)
        self.log_console.append("Vérification du jeton par une recherche Discogs…")
        self.refresh_controls()
        self.token_check.start()

    def discogs_token_checked(self):
        check = self.token_check
        self.token_check = None
        self.log_console.append(check.message)
        if check.valid:
            self.discogs_token = check.token
            try:
                if save_discogs_token(check.token):
                    self.log_console.append("Jeton mémorisé par Windows pour les prochains démarrages.")
            except OSError:
                self.log_console.append("Windows n’a pas pu mémoriser le jeton. Il reste disponible pour cette ouverture.")
        check.deleteLater()
        self.refresh_controls()
        if self.close_after_processing:
            self.close_after_processing = False
            self.close()

    def start_processing(self):
        if self.session is not None:
            return
        if not self.files_to_process:
            QMessageBox.information(self, "Tagger", "Ajoutez au moins un fichier MP3 avant de démarrer.")
            return
        if not any(option.isChecked() for option in (
            self.genre_check, self.style_check, self.cover_check, self.rating_check,
        )):
            QMessageBox.information(self, "Tagger", "Sélectionnez au moins une opération à effectuer.")
            return
        options = BatchOptions(
            timeout=self.timeout_slider.value(),
            force_tags=self.force_tags_check.isChecked(),
            process_genres=self.genre_check.isChecked(),
            process_styles=self.style_check.isChecked(),
            process_covers=self.cover_check.isChecked(),
            process_ratings=self.rating_check.isChecked(),
            replace_covers=self.replace_cover_check.isChecked(),
        )
        self.session = BatchSession.create(self.selected_tasks(), options)
        for index, statuses in enumerate(self.session.statuses):
            self.update_row_status(index, *statuses)
        self.log_console.clear()
        self.progress_bar.setRange(0, len(self.session.files))
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.run_session()

    def run_session(self):
        self.thread = TaggerThread(self.session, self.discogs_token)
        self.thread.progress.connect(self.update_row_status)
        self.thread.file_started.connect(self.show_file)
        self.thread.file_finished.connect(self.update_file_progress)
        self.thread.log.connect(self.log_console.append)
        self.thread.finished.connect(self.processing_finished)
        self.refresh_controls()
        self.thread.start()

    def pause_or_resume(self):
        if self.thread is not None:
            self.request_interruption("pause")
        elif self.session is not None:
            self.log_console.append("Reprise du traitement.")
            self.run_session()

    def stop_processing(self):
        if self.thread is not None:
            self.request_interruption("stop")
        elif self.session is not None:
            self.end_session(stopped=self.session.next_index < len(self.session.files))

    def request_interruption(self, action):
        if self.requested_action is not None:
            return
        self.requested_action = action
        self.thread.requestInterruption()
        self.refresh_controls()
        label = "Pause demandée" if action == "pause" else "Arrêt demandé"
        self.log_console.append(f"{label}. Le fichier en cours sera terminé.")

    def refresh_controls(self):
        editable = self.session is None
        running = self.thread is not None
        checking_token = self.token_check is not None
        waiting = self.requested_action is not None
        can_resume = not editable and self.session.next_index < len(self.session.files)
        for widget in (self.clear_btn, self.add_files_btn, self.add_folder_btn, *self.task_checkboxes):
            widget.setEnabled(editable)
        self.start_btn.setEnabled(editable and not checking_token)
        self.timeout_slider.setEnabled(not running)
        self.discogs_token_btn.setEnabled(not running and not checking_token)
        self.drop_area.setAcceptDrops(editable)
        self.table.setEditTriggers(self.table_edit_triggers if editable else QTableWidget.NoEditTriggers)
        pause_label = "METTRE EN PAUSE" if running or editable else "REPRENDRE"
        if self.requested_action == "pause":
            pause_label = "MISE EN PAUSE…"
        self.pause_btn.setText(pause_label)
        self.pause_btn.setEnabled(not checking_token and not waiting and (running or can_resume))
        self.stop_btn.setEnabled(not editable and not waiting)

    def restore_session(self):
        try:
            self.session = BatchSession.load(self.session_path)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.log_console.append(f"Impossible de restaurer la session enregistrée : {exc}")
            return
        if self.session is None:
            return
        options = self.session.options
        self.timeout_slider.setValue(options.timeout)
        self.force_tags_check.setChecked(options.force_tags)
        self.genre_check.setChecked(options.process_genres)
        self.style_check.setChecked(options.process_styles)
        self.cover_check.setChecked(options.process_covers)
        self.rating_check.setChecked(options.process_ratings)
        self.replace_cover_check.setChecked(options.replace_covers)
        for (path, artist, title), statuses in zip(self.session.files, self.session.statuses):
            self.populate_row(path, artist, title, statuses)
        self.update_file_count()
        self.progress_bar.setRange(0, len(self.session.files))
        self.progress_bar.show()
        self.update_file_progress(self.session.next_index)
        self.initial_scroll_row = next(discogs_retry_rows(self.session), self.session.next_index)
        self.log_console.append("Session en pause restaurée. Cliquez sur REPRENDRE pour continuer.")
        self.refresh_controls()

    def save_session(self):
        try:
            self.session.save(self.session_path)
        except OSError as exc:
            QMessageBox.warning(self, "Tagger", f"Impossible d’enregistrer la pause.\n{exc}")
            return False
        return True

    def update_row_status(self, index, genre_status, cover_status, rating_status):
        if genre_status:
            self.table.item(index, 3).setText(genre_status)
        if cover_status:
            self.table.item(index, 4).setText(cover_status)
        if rating_status:
            self.table.item(index, 5).setText(rating_status)

    def update_file_progress(self, count):
        self.progress_bar.setValue(count)

    def show_file(self, index):
        item = self.table.item(index, 0)
        if item is not None:
            self.table.scrollToItem(item, QTableWidget.PositionAtCenter)

    def showEvent(self, event):
        super().showEvent(event)
        if self.initial_scroll_row is not None:
            # Attendre que le tableau visible ait calculé la taille de sa zone de défilement.
            row = self.initial_scroll_row
            self.initial_scroll_row = None
            QTimer.singleShot(0, lambda: self.show_file(row))

    def processing_finished(self):
        self.thread.deleteLater()
        self.thread = None
        stopped = self.requested_action == "stop"
        self.requested_action = None
        if stopped or self.session.next_index == len(self.session.files):
            ready_to_close = self.end_session(stopped and self.session.next_index < len(self.session.files))
        else:
            ready_to_close = self.save_session()
            message = "Traitement en pause. Progression enregistrée." if ready_to_close else "Traitement en pause."
            self.log_console.append(message)
            self.refresh_controls()
        close_after_processing = self.close_after_processing
        self.close_after_processing = False
        if close_after_processing and ready_to_close:
            self.close()

    def end_session(self, stopped):
        try:
            self.session_path.unlink(missing_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Tagger", f"Impossible de supprimer la session enregistrée.\n{exc}")
            self.refresh_controls()
            return False
        saved, genres, covers, ratings, missing, discogs_interrupted = self.session.totals
        if stopped:
            pending = self.session.discogs.get("pending", [])
            discogs_interrupted += len(pending)
            for index, *_ in pending:
                self.update_row_status(index, "⚠ Discogs à réessayer", "", "")
        self.session = None
        self.refresh_controls()
        message = "Traitement interrompu." if stopped else "Traitement terminé."
        self.log_console.append(
            f"\n{message} {saved} fichier(s) modifié(s), {genres} genre(s), "
            f"{covers} pochette(s) et {ratings} notation(s) mis à jour."
        )
        if missing:
            self.log_console.append(f"{missing} recherche(s) sans résultat ou information à compléter.")
        if discogs_interrupted:
            self.log_console.append(f"{discogs_interrupted} recherche(s) Discogs à réessayer.")
        return True

    def closeEvent(self, event):
        if self.token_check is not None:
            event.ignore()
            self.close_after_processing = True
        elif self.thread is not None:
            event.ignore()
            self.close_after_processing = True
            self.request_interruption("pause")
        elif self.session is not None:
            if self.session.next_index == len(self.session.files):
                event.setAccepted(self.end_session(stopped=False))
            else:
                event.setAccepted(self.save_session())


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("Tagger")
    session_dir = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    try:
        session_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        QMessageBox.warning(None, "Tagger", f"Impossible d’ouvrir le dossier des sessions.\n{exc}")
        sys.exit(1)
    session_lock = QLockFile(str(session_dir / "session.lock"))
    session_lock.setStaleLockTime(0)
    if not session_lock.tryLock(0):
        QMessageBox.information(None, "Tagger", "Tagger est déjà ouvert ou le dossier des sessions est inaccessible.")
        sys.exit(1)
    try:
        window = MainWindow(session_dir / "session.json")
        window.show()
        exit_code = app.exec()
    finally:
        session_lock.unlock()
    sys.exit(exit_code)
