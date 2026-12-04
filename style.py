import os
import argparse
import requests
import time
import re
from dataclasses import dataclass
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, TCON, POPM, error

# Headers pour éviter d'être bloqué par Discogs
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
}

class DiscogsLookupError(Exception):
    """La réponse de Discogs ne permet pas de terminer la recherche."""


def _get_discogs_json(url, phase, *, params=None, retry_delay=None):
    try:
        response = requests.get(url, params=params, headers=HEADERS, timeout=10)
        if response.status_code == 429 and retry_delay is not None:
            time.sleep(retry_delay)
            response = requests.get(url, params=params, headers=HEADERS, timeout=10)
    except requests.Timeout as exc:
        raise DiscogsLookupError(f"{phase} : délai d’attente dépassé") from exc
    except requests.RequestException as exc:
        raise DiscogsLookupError(f"{phase} : erreur de connexion") from exc

    if response.status_code != 200:
        raise DiscogsLookupError(f"{phase} : HTTP {response.status_code}")

    try:
        data = response.json()
    except ValueError as exc:
        raise DiscogsLookupError(f"{phase} : réponse JSON illisible") from exc
    if not isinstance(data, dict):
        raise DiscogsLookupError(f"{phase} : réponse inattendue")
    return data


def get_discogs_genre_and_style(artist, title, delay=2.0):
    """Retourne le premier genre et le premier style d'une édition vérifiée."""
    data = _get_discogs_json(
        "https://api.discogs.com/database/search", "Recherche Discogs",
        params={"q": f"{artist} - {title}", "type": "release"}, retry_delay=delay * 2,
    )
    results = data.get("results")
    if not isinstance(results, list) or any(not isinstance(result, dict) for result in results):
        raise DiscogsLookupError("Recherche Discogs : liste de résultats manquante ou invalide")

    # Priorité aux éditions master, avec au plus trois fiches à vérifier.
    sorted_results = sorted(results, key=lambda result: result.get("type") != "master")
    title_lower = title.lower()
    for result in sorted_results[:3]:
        resource_url = result.get("resource_url")
        if not isinstance(resource_url, str) or not resource_url.strip():
            raise DiscogsLookupError("Recherche Discogs : lien vers une fiche manquant")

        time.sleep(0.5)
        detail_data = _get_discogs_json(resource_url, "Fiche Discogs")
        tracklist = detail_data.get("tracklist")
        if not isinstance(tracklist, list) or any(
            not isinstance(track, dict) or not isinstance(track.get("title"), str)
            for track in tracklist
        ):
            raise DiscogsLookupError("Fiche Discogs : liste des titres manquante ou invalide")

        if any(title_lower in track["title"].lower() for track in tracklist):
            genres = detail_data.get("genres", [])
            styles = detail_data.get("styles", [])
            for values in (genres, styles):
                if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                    raise DiscogsLookupError("Fiche Discogs : genres ou styles invalides")
            if genres or styles:
                return (genres or [None])[0], (styles or [None])[0]

    return None, None

def parse_filename(filename):
    """Extrait l'artiste et le titre du nom de fichier."""
    # Format attendu : Nomdelartiste - Nomdumorceau - ...
    name_without_ext = os.path.splitext(filename)[0]
    parts = name_without_ext.split(' - ')
    
    if len(parts) >= 2:
        artist = parts[0].strip()
        title = parts[1].strip()
        return artist, title
    
    return None, None

def get_rating_from_filename(filename):
    """Retourne le nombre d'étoiles associé au premier classement {1} à {49}."""
    match = re.search(r"\{([1-9]|[1-4][0-9])\}", filename)
    if not match:
        return None

    ranking = int(match.group(1))
    if ranking <= 9:
        return 5
    if ranking <= 19:
        return 4
    if ranking <= 29:
        return 3
    if ranking <= 39:
        return 2
    return 1

def process_file_rating(file_path):
    """Met à jour le tag ID3 POPM utilisé comme « Notation » par Windows."""
    stars = get_rating_from_filename(os.path.basename(file_path))
    if stars is None:
        return None, False

    # Valeurs POPM reconnues par l'affichage en étoiles de l'Explorateur Windows.
    rating_values = {1: 1, 2: 64, 3: 128, 4: 196, 5: 255}
    try:
        try:
            audio = ID3(file_path)
        except error:
            MP3(file_path).add_tags()
            audio = ID3(file_path)

        target_rating = rating_values[stars]
        rating_frames = [frame for key, frame in audio.items() if key.startswith("POPM")]
        frame_id = "POPM:Windows Media Player 9 Series"
        windows_frame = audio.get(frame_id)
        has_foreign_frame = any(frame.email != "Windows Media Player 9 Series" for frame in rating_frames)

        # Explorer Windows ne gère pas toujours correctement plusieurs cadres
        # POPM (par exemple un POPM:Mp3tag et un POPM Windows). On normalise donc
        # vers un seul cadre Windows et on conserve le compteur de lecture maximal.
        if windows_frame and not has_foreign_frame and windows_frame.rating == target_rating:
            return stars, False

        play_count = max((getattr(frame, "count", 0) for frame in rating_frames), default=0)
        audio.delall("POPM")
        audio.add(POPM(email="Windows Media Player 9 Series", rating=target_rating, count=play_count))
        audio.save()
        return stars, True
    except Exception as exc:
        print(f"Erreur lors de la mise à jour de la notation pour {file_path} : {exc}")
        return "error", False

def _read_tag_audio(file_path):
    try:
        return ID3(file_path)
    except (error, OSError):
        try:
            audio_mp3 = MP3(file_path)
            audio_mp3.add_tags()
            return audio_mp3.tags
        except Exception:
            print(f"Impossible de lire les tags pour {file_path}")
            return None


def _known(value):
    return bool(value) and value != "***"


def _genre_and_style(audio, *, include_grouper=False):
    genre = str(audio.get("TCON", "")).strip()
    style = ""
    # Le dernier groupe de parenthèses peut lui-même contenir des parenthèses.
    if genre.endswith(")"):
        depth = 1
        for index in range(len(genre) - 2, 0, -1):
            char = genre[index]
            if char == ")":
                depth += 1
            elif char == "(":
                depth -= 1
                if depth == 0:
                    if genre[index - 1] == " ":
                        genre, style = genre[:index].rstrip(), genre[index + 1:-1].strip()
                    break
    if include_grouper and not style:
        style = str(audio.get("TIT1", "")).strip()
    return genre, style


@dataclass
class _TagLookup:
    update_genre: bool
    update_style: bool
    values: tuple[str | None, str | None]
    marker_fields: frozenset[int]

    @property
    def searched(self):
        return self.update_genre or self.update_style


def _lookup_tags(audio, artist, title, lookup, force, process_genre, process_style):
    existing_genre, existing_style = _genre_and_style(audio, include_grouper=process_style)
    update_genre = process_genre and (force or not existing_genre)
    update_style = process_style and (update_genre or _known(existing_genre)) and (force or not existing_style)
    new_genre = new_style = None
    if update_genre or update_style:
        print(f"Recherche Discogs pour : {artist} - {title}...")
        new_genre, new_style = (value.strip() if value else None for value in lookup(artist, title))
    target_genre = new_genre if update_genre else existing_genre
    update_style = update_style and _known(target_genre)
    values = new_genre, new_style if update_style else None
    marker_fields = set()
    if update_genre and existing_genre != "***" and not _known(new_genre):
        marker_fields.add(0)
    if update_style and _known(existing_style) and not _known(new_style):
        marker_fields.add(1)
    return _TagLookup(update_genre, update_style, values, frozenset(marker_fields))


def _save_tag_lookup(file_path, audio, lookup, *, process_genre, process_style, force):
    modified = False
    existing_genre, existing_style = _genre_and_style(audio, include_grouper=process_style)
    update_genre = lookup.update_genre and (force or not existing_genre)
    new_genre, new_style = lookup.values
    genre = (new_genre or "***") if update_genre else existing_genre
    update_style = lookup.update_style and _known(genre) and (force or not existing_style)
    style = new_style if update_style else existing_style
    search_failed = (update_genre and not _known(new_genre)) or (update_style and not _known(new_style))
    genre_updated = update_genre and _known(genre) and genre.casefold() != existing_genre.casefold()

    if process_genre and 'TCOM' in audio:
        print(f"Suppression du compositeur pour : {os.path.basename(file_path)}")
        audio.delall('TCOM')
        modified = True

    if process_genre or process_style:
        formatted_genre = f"{genre} ({style})" if _known(genre) and _known(style) else genre
        if formatted_genre and formatted_genre.casefold() != str(audio.get("TCON", "")).strip().casefold():
            audio.add(TCON(encoding=3, text=[formatted_genre]))
            print(f"Genre enregistré : {formatted_genre}")
            modified = True
        if "TIT1" in audio:
            audio.delall("TIT1")
            modified = True

    if modified:
        try:
            audio.save(file_path)
            return genre_updated, True, search_failed, lookup.searched
        except Exception as e:
            print(f"Erreur lors de la sauvegarde du tag : {e}")
            return False, False, search_failed, lookup.searched
    
    return False, False, search_failed, lookup.searched


def process_file_tags(file_path, artist, title, delay, force=False, *, process_genre=True, process_style=True):
    """Supprime le compositeur et renseigne le genre et le style Discogs."""
    audio = _read_tag_audio(file_path)
    if audio is None:
        return False, False, False, False
    lookup = _lookup_tags(
        audio, artist, title,
        lambda artist, title: get_discogs_genre_and_style(artist, title, delay),
        force, process_genre, process_style,
    )
    return _save_tag_lookup(file_path, audio, lookup, process_genre=process_genre, process_style=process_style, force=force)


@dataclass
class DiscogsTagOutcome:
    index: int
    updated: bool = False
    saved: bool = False
    missing: bool = False
    searched: bool = False
    error: str = ""


class DiscogsTagBatch:
    """Vérifie trois absences avant d'écrire des genres *** ou d'effacer des styles."""

    def __init__(self, files, delay, force, process_genre=True, process_style=True, log=print):
        self.files = files
        self.delay = delay
        self.force = force
        self.process_genre = process_genre
        self.process_style = process_style
        self.log = log
        self.pending = []
        self.references = {}
        self.blocked = ""
        self.next_lookup_time = 0

    def pause_state(self):
        return {
            "pending": [
                (index, lookup.update_genre, lookup.update_style, lookup.values, sorted(lookup.marker_fields))
                for index, lookup in self.pending
            ],
            "references": [[field, *reference] for field, reference in self.references.items()],
            "blocked": self.blocked,
        }

    def restore_state(self, state):
        self.pending = []
        for index, update_genre, update_style, values, fields in state["pending"]:
            marker_fields = frozenset(fields)
            if 1 in marker_fields:
                audio = _read_tag_audio(self.files[index][0])
                existing_genre, existing_style = (
                    _genre_and_style(audio, include_grouper=self.process_style) if audio is not None else ("", "")
                )
                genre = values[0] if update_genre else existing_genre
                if not _known(genre):
                    update_style = False
                if not update_style or not _known(existing_style):
                    marker_fields -= {1}
            self.pending.append((index, _TagLookup(update_genre, update_style, tuple(values), marker_fields)))
        self.references = {
            field: (artist, title, value) for field, artist, title, value in state["references"]
        }
        self.blocked = state["blocked"]

    def _lookup(self, artist, title):
        if self.blocked:
            raise DiscogsLookupError(self.blocked)
        time.sleep(max(0, self.next_lookup_time - time.monotonic()))
        try:
            return get_discogs_genre_and_style(artist, title, self.delay)
        finally:
            self.next_lookup_time = time.monotonic() + self.delay

    def process(self, index):
        file_path, artist, title = self.files[index]
        audio = _read_tag_audio(file_path)
        if audio is None:
            return [DiscogsTagOutcome(index)]
        try:
            lookup = _lookup_tags(
                audio, artist, title, self._lookup, self.force, self.process_genre, self.process_style,
            )
        except DiscogsLookupError as exc:
            reason = str(exc)
            return self.finish(error=reason) + [DiscogsTagOutcome(index, error=reason)]

        for field, value in enumerate(lookup.values):
            if value and value != "***":
                self.references[field] = (artist, title, value)

        if lookup.marker_fields:
            self.pending.append((index, lookup))
            if sum(bool(candidate.marker_fields) for _, candidate in self.pending) < 3:
                return []
            try:
                self._check_references()
            except DiscogsLookupError as exc:
                self.blocked = str(exc)
                self.log(f"Contrôle Discogs interrompu. {self.blocked}. Recherche des genres et styles suspendue.")
            return self.finish(error=self.blocked)

        outcomes = self.finish() if any(value and value != "***" for value in lookup.values) else []
        return outcomes + [self._save(index, audio, lookup)]

    def _check_references(self):
        fields = set().union(*(lookup.marker_fields for _, lookup in self.pending))
        references = {field: self.references[field] for field in fields if field in self.references}
        missing = fields - references.keys()
        pending_indexes = {index for index, _ in self.pending}
        for index, (file_path, artist, title) in enumerate(self.files):
            if not missing:
                break
            if index in pending_indexes or not (artist and title):
                continue
            try:
                values = _genre_and_style(ID3(file_path), include_grouper=True)
            except (error, OSError):
                continue
            if not _known(values[0]):
                continue
            for field in sorted(missing):
                if values[field] and values[field] != "***":
                    references[field] = (artist, title, values[field])
                    missing.remove(field)
        if missing:
            raise DiscogsLookupError("Aucun MP3 de référence renseigné pour les champs à vérifier")

        queries = {}
        for field, (artist, title, value) in references.items():
            queries.setdefault((artist, title), {})[field] = value
        for (artist, title), expected in queries.items():
            self.log(f"Contrôle Discogs après trois résultats manquants avec {artist} - {title}.")
            values = self._lookup(artist, title)
            for field, value in expected.items():
                if (values[field] or "").strip().casefold() != value.strip().casefold():
                    label = ("genre", "style")[field]
                    raise DiscogsLookupError(f"{artist} - {title} : {label} de référence non retrouvé")
                self.references[field] = (artist, title, value)
        self.log("Contrôle Discogs réussi. Enregistrement des résultats en attente.")

    def _save(self, index, audio, lookup):
        file_path = self.files[index][0]
        return DiscogsTagOutcome(index, *_save_tag_lookup(
            file_path, audio, lookup, process_genre=self.process_genre, process_style=self.process_style, force=self.force,
        ))

    def finish(self, *, error=""):
        outcomes = []
        for index, lookup in self.pending:
            if error:
                outcomes.append(DiscogsTagOutcome(index, error=error))
                continue
            # Les pochettes ou notations peuvent avoir évolué pendant l'attente.
            audio = _read_tag_audio(self.files[index][0])
            if audio is None:
                outcomes.append(DiscogsTagOutcome(index, error="Lecture du MP3 impossible"))
            else:
                outcomes.append(self._save(index, audio, lookup))
        self.pending.clear()
        return outcomes

def main():
    parser = argparse.ArgumentParser(description="Renseigne le genre des MP3 au format « Genre (Style) » et vide Grouper.")
    parser.add_argument("directory", help="Chemin du dossier contenant les fichiers MP3")
    parser.add_argument("-t", "--timeout", type=float, default=2.0, help="Temporisation en secondes entre chaque récupération (défaut: 2.0)")
    parser.add_argument("-s", "--start", help="Nom du fichier MP3 par lequel commencer le traitement (utile pour reprendre après un arrêt)")
    parser.add_argument("-F", "--force", action="store_true", help="Force la recherche Discogs même si un genre est déjà présent")

    
    args = parser.parse_args()
    target_dir = os.path.abspath(args.directory)
    
    if not os.path.isdir(target_dir):
        print(f"Erreur : Le dossier '{target_dir}' n'existe pas.")
        return

    print(f"Traitement du dossier : {target_dir}")
    print(f"Temporisation : {args.timeout}s")
    
    files = sorted([f for f in os.listdir(target_dir) if f.lower().endswith('.mp3')])
    
    if not files:
        print("Aucun fichier MP3 trouvé.")
        return

    start_index = 0
    # Si un fichier de départ est spécifié, on traite la liste à partir de ce fichier.
    if args.start:
        try:
            # On cherche l'index du fichier (ou le premier fichier qui suit alphabétiquement)
            start_index = 0
            found = False
            for i, f in enumerate(files):
                if f >= args.start:
                    start_index = i
                    found = True
                    break
            
            if found:
                print(f"Reprise du traitement à partir de : {files[start_index]}")
            else:
                print(f"Avertissement : Le fichier '{args.start}' (ou suivant) n'a pas été trouvé. Début au premier fichier.")
        except Exception as e:
            print(f"Erreur lors de la recherche du point de départ : {e}")

    updated_count = 0
    saved_count = 0
    interrupted_count = 0
    missing_files = []
    
    script_dir = os.path.dirname(os.path.abspath(__file__))
    missing_path = os.path.join(script_dir, "manquants.txt")
    tasks = [(os.path.join(target_dir, filename), *parse_filename(filename)) for filename in files]
    batch = DiscogsTagBatch(tasks, args.timeout, args.force)

    def report_discogs(outcomes):
        nonlocal updated_count, saved_count, interrupted_count
        for outcome in outcomes:
            filename = files[outcome.index]
            if outcome.error:
                interrupted_count += 1
                print(f"Discogs à réessayer pour {filename} ({outcome.error}).")
                continue
            saved_count += int(outcome.saved)
            updated_count += int(outcome.updated)
            if outcome.missing:
                missing_files.append(filename)
                with open(missing_path, "a", encoding="utf-8") as f:
                    f.write(f"{filename}\n")

    try:
        for index in range(start_index, len(tasks)):
            _, artist, title = tasks[index]
            if artist and title:
                report_discogs(batch.process(index))
            else:
                print(f"Format de nom invalide pour : {files[index]} (Attendu: Artiste - Titre)")
        report_discogs(batch.finish())
    except KeyboardInterrupt:
        report_discogs(batch.finish(error="Traitement interrompu"))
        print("\nArrêt demandé par l'utilisateur.")

    print(f"\nTerminé. {saved_count} fichiers modifiés (dont {updated_count} genres récupérés).")
    if missing_files:
        print(f"{len(missing_files)} fichiers non trouvés sur Discogs (listés dans {missing_path}).")
    if interrupted_count:
        print(f"{interrupted_count} recherche(s) Discogs à réessayer.")

if __name__ == "__main__":
    main()
