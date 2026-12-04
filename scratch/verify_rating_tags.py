import os
import sys
import tempfile

from mutagen.id3 import ID3, POPM

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from style import process_file_rating


CASES = ((1, 5, 255), (9, 5, 255), (10, 4, 196), (19, 4, 196),
         (20, 3, 128), (29, 3, 128), (30, 2, 64), (39, 2, 64),
         (40, 1, 1), (49, 1, 1))
FRAME_ID = "POPM:Windows Media Player 9 Series"

with tempfile.TemporaryDirectory() as directory:
    for rank, expected_stars, expected_value in CASES:
        path = os.path.join(directory, f"Artiste - Titre - {{{rank}}}.mp3")
        ID3().save(path)
        stars, changed = process_file_rating(path)
        saved_value = ID3(path)[FRAME_ID].rating
        assert (stars, changed, saved_value) == (expected_stars, True, expected_value)

    out_of_range = os.path.join(directory, "Artiste - Titre - {50}.mp3")
    ID3().save(out_of_range)
    assert process_file_rating(out_of_range) == (None, False)
    assert FRAME_ID not in ID3(out_of_range)

    mp3tag_rating = os.path.join(directory, "Artiste - Titre - {20}.mp3")
    tags = ID3()
    tags.add(POPM(email="Mp3tag", rating=0, count=17))
    tags.save(mp3tag_rating)
    assert process_file_rating(mp3tag_rating) == (3, True)
    checked = ID3(mp3tag_rating)
    assert checked[FRAME_ID].rating == 128
    assert getattr(checked[FRAME_ID], "count", 0) == 17
    assert [key for key in checked if key.startswith("POPM")] == [FRAME_ID]

print("Notations POPM écrites et relues avec succès ; {50} ignoré ; Mp3tag synchronisé.")
