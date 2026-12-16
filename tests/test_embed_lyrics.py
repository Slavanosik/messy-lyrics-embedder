import json
import os
import tempfile
import unittest
from typing import Any, Dict, List

import embed_lyrics as el


class FakeLRCLib:
    def __init__(self, responses: Dict[str, List[Dict[str, Any]]]):
        self.responses = responses

    def search(self, params: Dict[str, str]) -> List[Dict[str, Any]]:
        q = params.get("q") or f"{params.get('artist_name', '')} {params.get('track_name', '')}"
        q_low = q.lower()
        for key, val in self.responses.items():
            if key.lower() in q_low:
                return val
        return []


class TestFilenameCleaningAndParsing(unittest.TestCase):
    def test_url_encoded_and_site_watermark(self):
        artist, title, slug = el.parse_filename(
            "MGMT%20%e2%80%94%20Little%20Dark%20Age%20%28www.lightaudio.ru%29"
        )
        self.assertEqual(artist, "MGMT")
        self.assertEqual(title, "Little Dark Age")
        self.assertIsNone(slug)

    def test_unicode_fancy_font_and_sped_up(self):
        artist, title, slug = el.parse_filename(
            "𝐓𝐘𝐋𝐄𝐑, 𝐓𝐇𝐄 𝐂𝐑𝐄𝐀𝐓𝐎𝐑 - 𝐍𝐄𝐖 𝐌𝐀𝐆𝐈𝐂 𝐖𝐀𝐍𝐃 (𝐒𝐏𝐄𝐃 𝐔𝐏 & 𝐄𝐃𝐈𝐓𝐄𝐃 𝐀𝐔𝐃𝐈𝐎)"
        )
        self.assertEqual(artist, "TYLER, THE CREATOR")
        self.assertEqual(el.strip_artist_extras(artist), "TYLER, THE CREATOR")
        self.assertEqual(el.strip_title_extras(title), "NEW MAGIC WAND")
        self.assertIsNone(slug)

    def test_vk_underscore_and_numeric_id(self):
        artist, title, slug = el.parse_filename("Radiohead_-_Let_Down_47843437")
        self.assertEqual(artist, "Radiohead")
        self.assertEqual(title, "Let Down")
        self.assertIsNone(slug)

    def test_hyphen_slug_with_duplicate_prefix(self):
        artist, title, slug = el.parse_filename("egor-kreed-egor-kreed-samaya-samaya-76")
        self.assertIsNone(artist)
        self.assertIsNone(title)
        self.assertEqual(slug, "egor kreed samaya samaya")

    def test_strip_artist_parenthetical_translation(self):
        self.assertEqual(el.strip_artist_extras("Katy Perry (Кэти Перри)"), "Katy Perry")

    def test_transliteration_similarity(self):
        self.assertGreaterEqual(el.similarity("Sankt-Peterburg", "Санкт-Петербург"), 0.9)


class TestSpamAndInstrumentalGuards(unittest.TestCase):
    def test_spam_lyrics_rejected(self):
        spam = "http://muzmo.ru - Бесплатная музыка!\nArtist - Track\nDownload now"
        self.assertFalse(el.is_valid_existing_lyrics(spam))

    def test_real_lyrics_preserved(self):
        real = (
            "When the light is running low\n"
            "And the shadows start to grow\n"
            "And the places that you know\n"
            "Seem like fantasy\n"
        )
        self.assertTrue(el.is_valid_existing_lyrics(real))

    def test_underscore_and_url_encoded_instrumental_skipped(self):
        client = FakeLRCLib({})
        for fn in (
            "Artist_-_Track_Instrumental_(SkySound.cc).mp3",
            "Artist%20%e2%80%94%20Track%20%28Instrumental%29.mp3",
        ):
            meta = {
                "filename": fn,
                "ext": ".mp3",
                "valid": True,
                "duration": 200.0,
                "has_lyrics": False,
                "tag_artist": "Artist",
                "tag_title": "Track",
                "tag_album": None,
                "error": None,
            }
            res = el.find_lyrics_for_track(meta, client)
            self.assertEqual(res["status"], "skipped")
            self.assertEqual(res["reason"], "explicit_instrumental_name")

    def test_short_sfx_skipped(self):
        client = FakeLRCLib({})
        meta = {
            "filename": "door_sfx.mp3",
            "ext": ".mp3",
            "valid": True,
            "duration": 1.4,
            "has_lyrics": False,
            "tag_artist": None,
            "tag_title": None,
            "tag_album": None,
            "error": None,
        }
        res = el.find_lyrics_for_track(meta, client)
        self.assertEqual(res["status"], "skipped")
        self.assertIn("too_short", res["reason"])


class TestScoringAndSyncedSelection(unittest.TestCase):
    def test_swapped_artist_and_title_matches(self):
        client = FakeLRCLib(
            {
                "eleanor rigby": [
                    {
                        "artistName": "Cody Fry",
                        "trackName": "Eleanor Rigby",
                        "duration": 284.0,
                        "instrumental": False,
                        "plainLyrics": "Ah, look at all the lonely people\n" * 4,
                        "syncedLyrics": "[00:05.00] Ah, look at all the lonely people\n" * 4,
                    }
                ]
            }
        )
        meta = {
            "filename": "Eleanor_Rigby_-_Cody_Fry_The_Beatles_73217371.mp3",
            "ext": ".mp3",
            "valid": True,
            "duration": 283.9,
            "has_lyrics": False,
            "tag_artist": "Eleanor Rigby",
            "tag_title": "Cody Fry (The Beatles)",
            "tag_album": None,
            "error": None,
        }
        res = el.find_lyrics_for_track(meta, client, prefer_synced=False)
        self.assertEqual(res["status"], "found")
        self.assertFalse(res["synced"])
        self.assertEqual(res["matched_artist"], "Cody Fry")

        res_synced = el.find_lyrics_for_track(meta, client, prefer_synced=True)
        self.assertEqual(res_synced["status"], "found")
        self.assertTrue(res_synced["synced"])
        self.assertIn("[00:05.00]", res_synced["lyrics"])

    def test_custom_map_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "map.json")
            with open(p, "w", encoding="utf-8") as fp:
                json.dump(
                    {
                        "boss.ogg": {"artist": "Toby Fox", "title": "BIG SHOT", "synced": True},
                        "song.ogg": ["Artist", "Title"],
                    },
                    fp,
                )
            loaded = el.load_custom_map(p)
            self.assertEqual(loaded["boss.ogg"]["artist"], "Toby Fox")
            self.assertTrue(loaded["boss.ogg"]["synced"])
            self.assertEqual(loaded["song.ogg"]["title"], "Title")
            self.assertFalse(loaded["song.ogg"]["synced"])


class TestAndroidBridge(unittest.TestCase):
    def test_embedded_copy_is_identical_to_root(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        root_py = os.path.join(repo_root, "embed_lyrics.py")
        android_py = os.path.join(repo_root, "android", "app", "src", "main", "python", "embed_lyrics.py")
        if os.path.exists(android_py):
            with open(root_py, "r", encoding="utf-8") as f1, open(android_py, "r", encoding="utf-8") as f2:
                self.assertEqual(f1.read(), f2.read())

    def test_discover_process_and_progress_cache(self):
        import sys
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        android_py_dir = os.path.join(repo_root, "android", "app", "src", "main", "python")
        if android_py_dir not in sys.path:
            sys.path.insert(0, android_py_dir)
        import android_bridge as ab

        with tempfile.TemporaryDirectory() as tmp:
            song_path = os.path.join(tmp, "Artist - Song.mp3")
            with open(song_path, "wb") as fp:
                fp.write(b"not-a-real-mp3")
            prog_path = os.path.join(tmp, "progress.json")

            ab.clear_progress(prog_path)
            disc = json.loads(ab.discover_and_filter(tmp, recursive=True, progress_path=prog_path))
            self.assertEqual(disc["total_files"], 1)
            self.assertEqual(disc["cached_count"], 0)
            self.assertEqual(disc["pending"], ["Artist - Song.mp3"])

            res = json.loads(
                ab.process_one_file(
                    tmp,
                    "Artist - Song.mp3",
                    prefer_synced=False,
                    overwrite=False,
                    dry_run=False,
                    client=FakeLRCLib({}),
                )
            )
            self.assertEqual(res["status"], "skipped")
            self.assertEqual(ab.save_progress(prog_path), 1)
            self.assertTrue(os.path.isfile(prog_path))

            disc2 = json.loads(ab.discover_and_filter(tmp, recursive=True, progress_path=prog_path))
            self.assertEqual(disc2["cached_count"], 1)
            self.assertEqual(disc2["pending"], [])
            self.assertTrue(ab.clear_progress(prog_path))
            self.assertFalse(os.path.exists(prog_path))


if __name__ == "__main__":
    unittest.main()
