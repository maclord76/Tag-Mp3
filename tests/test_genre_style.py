import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import ID3, TCON, TIT1, TIT2

from style import DiscogsLookupError, DiscogsTagBatch, process_file_tags


class GenreStyleTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def track(self, title, *, genre="", grouper=""):
        path = self.root / f"Artiste - {title}.mp3"
        tags = ID3()
        tags.add(TIT2(encoding=3, text=[title]))
        if genre:
            tags.add(TCON(encoding=3, text=[genre]))
        if grouper:
            tags.add(TIT1(encoding=3, text=[grouper]))
        tags.save(path)
        return str(path), "Artiste", title

    def assert_genre(self, track, genre):
        tags = ID3(track[0])
        self.assertEqual(str(tags.get("TCON", "")), genre)
        self.assertNotIn("TIT1", tags)
        self.assertEqual(str(tags["TIT2"]), track[2])

    def test_existing_style_moves_out_of_grouper_without_lookup(self):
        track = self.track("Migration", genre="Pop", grouper="Punk")
        with patch("style.get_discogs_genre_and_style") as lookup:
            self.assertEqual(process_file_tags(*track, 0), (False, True, False, False))
            self.assertEqual(process_file_tags(*track, 0), (False, False, False, False))
        lookup.assert_not_called()
        self.assert_genre(track, "Pop (Punk)")

    def test_style_only_does_not_search_without_a_known_genre(self):
        for genre in ("***", ""):
            with self.subTest(genre=genre):
                track = self.track("Indéterminé", genre=genre, grouper="Punk")
                with patch("style.get_discogs_genre_and_style") as lookup:
                    process_file_tags(*track, 0, force=True, process_genre=False)
                lookup.assert_not_called()
                self.assert_genre(track, genre)

    def test_style_lookup_preserves_existing_base_genre(self):
        track = self.track("Style", genre="Pop (Ancien)", grouper="Autre")
        with patch("style.get_discogs_genre_and_style", return_value=("Rock", "Punk (UK)")) as lookup:
            process_file_tags(*track, 0, force=True, process_genre=False)
            self.assert_genre(track, "Pop (Punk (UK))")
            process_file_tags(*track, 0, force=True, process_style=False)
            self.assert_genre(track, "Rock (Punk (UK))")
        self.assertEqual(lookup.call_count, 2)

    def test_error_preserves_existing_tags(self):
        track = self.track("Panne", genre="Pop", grouper="Punk")
        before = Path(track[0]).read_bytes()
        batch = DiscogsTagBatch([track], 0, True)
        with patch("style.get_discogs_genre_and_style", side_effect=DiscogsLookupError("HTTP 429")):
            self.assertEqual(batch.process(0)[0].error, "HTTP 429")
        self.assertEqual(Path(track[0]).read_bytes(), before)

    def test_missing_style_writes_only_the_genre(self):
        for index, result in enumerate((None, "***")):
            track = self.track(str(index))
            with patch("style.get_discogs_genre_and_style", return_value=("Pop", result)):
                outcome, = DiscogsTagBatch([track], 0, False).process(0)
            self.assertTrue(outcome.saved)
            self.assert_genre(track, "Pop")

    def test_old_style_placeholders_are_removed_without_lookup(self):
        tracks = [
            self.track("Ancien genre", genre="Pop (***)"),
            self.track("Ancien Grouper", genre="Pop", grouper="***"),
        ]
        with patch("style.get_discogs_genre_and_style") as lookup:
            for track in tracks:
                process_file_tags(*track, 0)
                self.assert_genre(track, "Pop")
        lookup.assert_not_called()

    def test_missing_style_requires_a_reference_before_overwriting_known_styles(self):
        tracks = [self.track(str(index), genre="Pop (Punk)") for index in range(3)]
        tracks.append(self.track("Référence ignorée", genre="***", grouper="Punk"))
        tracks.append(self.track("Référence", genre="Pop (Punk)"))
        batch = DiscogsTagBatch(tracks, 0, True, process_genre=False, log=lambda _: None)
        with patch("style.get_discogs_genre_and_style", side_effect=[
            ("Pop", None), ("Pop", None), ("Pop", None), ("Pop", "Punk"),
        ]) as lookup:
            self.assertEqual(batch.process(0), [])
            self.assertEqual(batch.process(1), [])
            outcomes = batch.process(2)
        self.assertEqual([outcome.index for outcome in outcomes if outcome.missing and outcome.saved], [0, 1, 2])
        self.assertEqual(lookup.call_args.args[1], "Référence")
        for track in tracks[:3]:
            self.assert_genre(track, "Pop")

    def test_resumes_an_old_pending_placeholder_without_writing_it(self):
        track = self.track("Style absent", genre="Pop")
        batch = DiscogsTagBatch([track], 0, False)
        batch.restore_state({
            "pending": [(0, False, True, (None, None), [1])],
            "references": [],
            "blocked": "",
        })
        self.assertEqual(batch.pause_state()["pending"][0][-1], [])
        self.assertEqual([outcome.index for outcome in batch.finish()], [0])
        self.assert_genre(track, "Pop")

    def test_resumes_old_pending_markers_without_appending_style_to_unknown_genre(self):
        tracks = [self.track("Genre absent"), self.track("Genre marqueur", genre="***", grouper="Punk")]
        batch = DiscogsTagBatch(tracks, 0, True)
        batch.restore_state({
            "pending": [
                (0, True, True, (None, None), [0, 1]),
                (1, False, True, (None, None), [1]),
            ],
            "references": [],
            "blocked": "",
        })
        self.assertEqual([pending[-1] for pending in batch.pause_state()["pending"]], [[0], []])
        self.assertEqual([outcome.index for outcome in batch.finish()], [0, 1])
        for track in tracks:
            self.assert_genre(track, "***")


if __name__ == "__main__":
    unittest.main()
