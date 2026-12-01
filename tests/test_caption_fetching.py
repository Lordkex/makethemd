"""Caption fetching through yt-dlp page dumps without changing the process's working directory."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("torch", None)  # the app must import without Whisper

from makethemd import app

URL = "https://www.tiktok.com/@user/video/7300000000000000000"
SUBTITLES = [
    {"Url": "https://v16-webapp.tiktok.com/mt.vtt", "Format": "webvtt", "LanguageCodeName": "hun-HU", "Source": "MT"},
    {"Url": "https://v16-webapp.tiktok.com/asr.vtt", "Format": "webvtt", "LanguageCodeName": "eng-US", "Source": "ASR"},
]
PAGE = f'<script>{{"video":{{"subtitleInfos":{json.dumps(SUBTITLES)}}}}}</script>'


def fake_ytdlp(pages: dict[str, str], returncode: int = 0, seen: list | None = None):
    """Stands in for subprocess.run: writes the given .dump files into the child's cwd."""
    def run(command, *, cwd, **kwargs):
        if seen is not None:
            seen.append((command, cwd, os.getcwd()))
        for name, text in pages.items():
            Path(cwd, name).write_text(text, encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode)
    return run


class PageDumpTests(unittest.TestCase):
    def test_dump_runs_in_its_own_folder_and_keeps_the_process_cwd(self):
        seen = []
        before = os.getcwd()
        with patch.object(app.subprocess, "run", side_effect=fake_ytdlp({"a.dump": "one", "b.dump": "two"},
                                                                          seen=seen)):
            text = app._ytdlp_page_dumps(URL)
        self.assertEqual(text, "one\ntwo")
        self.assertEqual(os.getcwd(), before)
        command, child_cwd, cwd_during_run = seen[0]
        self.assertEqual(cwd_during_run, before)  # nothing switched the whole process
        self.assertNotEqual(Path(child_cwd).resolve(), Path(before).resolve())
        self.assertFalse(Path(child_cwd).exists())  # the temporary folder is removed
        self.assertEqual(command[:3], [sys.executable, "-m", "yt_dlp"])
        self.assertIn("--write-pages", command)
        self.assertEqual(command[-2:], ["--", URL])  # a URL starting with "-" is not an option

    def test_pages_saved_before_an_error_are_still_used(self):
        with patch.object(app.subprocess, "run", side_effect=fake_ytdlp({"page.dump": PAGE}, returncode=1)):
            self.assertIn("subtitleInfos", app._ytdlp_page_dumps(URL))

    def test_no_dump_gives_empty_text(self):
        with patch.object(app.subprocess, "run", side_effect=fake_ytdlp({})):
            self.assertEqual(app._ytdlp_page_dumps(URL), "")


class TikTokCaptionTests(unittest.TestCase):
    def fetch(self, lang):
        vtt = MagicMock(text="WEBVTT\n\n00:00.000 --> 00:01.000\nszia\n")
        with patch.object(app, "_ytdlp_page_dumps", return_value=PAGE), \
             patch.object(app, "fetch_public_url", return_value=vtt) as fetch:
            text = app._tiktok_caption_text(URL, lang)
        return text, fetch.call_args.args[0]

    def test_requested_language_is_chosen(self):
        self.assertEqual(self.fetch("hu"), ("szia", "https://v16-webapp.tiktok.com/mt.vtt"))

    def test_original_speech_is_preferred_otherwise(self):
        self.assertEqual(self.fetch(None)[1], "https://v16-webapp.tiktok.com/asr.vtt")

    def test_page_without_subtitles_gives_none(self):
        with patch.object(app, "_ytdlp_page_dumps", return_value="<html></html>"):
            self.assertIsNone(app._tiktok_caption_text(URL, None))


if __name__ == "__main__":
    unittest.main()
