import io
import unittest
from unittest.mock import MagicMock, patch

from makethemd import app
from markitdown import MarkItDown
from markitdown._stream_info import StreamInfo
from markitdown.converters import _youtube_converter as yc


URL = "https://www.youtube.com/watch?v=1CFgwfD_xYQ"
PAGE_TEXT = "# YouTube\n\n## Cím\n"
CAPTIONS = {"title": "Cím", "duration": 60, "automatic_captions": {"hu": [{}]}}
PAGE_HTML = b'<html><head><title>C\xc3\xadm - YouTube</title><meta property="og:title" content="C\xc3\xadm"></head></html>'


class YoutubeBlockTests(unittest.TestCase):
    def missing(self, info, blocked=False, capable=True):
        with patch.object(app, "probe_media_info", return_value=info), \
             patch.object(app, "IS_YOUTUBE_TRANSCRIPT_CAPABLE", capable):
            with self.assertRaises(app.TranscriptMissingError) as ctx:
                app.ensure_real_transcript(URL, PAGE_TEXT, blocked=blocked)
        return ctx.exception

    def test_reported_block_means_blocked(self):
        ex = self.missing(CAPTIONS, blocked=True)
        self.assertTrue(ex.blocked)
        self.assertEqual(str(ex), app.t("err_captions_blocked"))
        self.assertEqual(ex.candidate["url"], URL)  # Whisper can still transcribe it

    def test_reported_block_without_video_info_is_still_a_block(self):
        ex = self.missing(None, blocked=True)
        self.assertTrue(ex.blocked)
        self.assertIsNone(ex.candidate)

    def test_captions_exist_but_not_served_is_not_assumed_to_be_a_block(self):
        # earlier this was guessed to be an IP block and deferred every later YouTube link
        ex = self.missing(CAPTIONS)
        self.assertFalse(ex.blocked)
        self.assertEqual(str(ex), app.t("err_transcript_fetch_failed"))
        self.assertEqual(ex.candidate["url"], URL)

    def test_convert_link_passes_the_converter_flag_on(self):
        md = MagicMock()
        md.convert.return_value = yc.YouTubeConverterResult(PAGE_TEXT, transcript_blocked=True)
        with patch.object(app, "probe_media_info", return_value=CAPTIONS):
            with self.assertRaises(app.TranscriptMissingError) as ctx:
                app.convert_link(md, URL, None)
        self.assertTrue(ctx.exception.blocked)

    def test_missing_library_is_not_reported_as_a_block(self):
        info = {"title": "Cím", "duration": 60, "automatic_captions": {"hu": [{}]}}
        with patch.object(app, "probe_media_info", return_value=info), \
             patch.object(app, "IS_YOUTUBE_TRANSCRIPT_CAPABLE", False):
            with self.assertRaises(app.TranscriptMissingError) as ctx:
                app.ensure_real_transcript(URL, PAGE_TEXT)
        self.assertFalse(ctx.exception.blocked)
        self.assertEqual(str(ctx.exception), app.t("err_transcript_lib_missing"))
        self.assertEqual(ctx.exception.candidate["url"], URL)

    def test_no_captions_is_not_a_block(self):
        with patch.object(app, "probe_media_info", return_value={"title": "Cím"}):
            with self.assertRaises(app.TranscriptMissingError) as ctx:
                app.ensure_real_transcript(URL, PAGE_TEXT)
        self.assertFalse(ctx.exception.blocked)

    def test_blocked_converter_reports_it_through_markitdown(self):
        if not yc.IS_YOUTUBE_TRANSCRIPT_CAPABLE:
            self.skipTest("youtube-transcript-api nincs telepítve")
        api = MagicMock()
        api.return_value.list.side_effect = yc.RequestBlocked("1CFgwfD_xYQ")
        info = StreamInfo(url=URL, mimetype="text/html", extension=".html", charset="utf-8")
        with patch.object(yc, "YouTubeTranscriptApi", api):
            result = MarkItDown().convert_stream(io.BytesIO(PAGE_HTML), stream_info=info)
        self.assertTrue(result.transcript_blocked)  # not swallowed and replaced by the HTML converter
        self.assertIn("## Cím", result.markdown)
        self.assertNotIn("### Transcript", result.markdown)
        api.return_value.fetch.assert_not_called()  # no further requests once blocked

    def test_transcript_is_not_flagged(self):
        if not yc.IS_YOUTUBE_TRANSCRIPT_CAPABLE:
            self.skipTest("youtube-transcript-api nincs telepítve")
        api = MagicMock()
        api.return_value.list.return_value = [MagicMock(language_code="hu")]
        api.return_value.fetch.return_value = [MagicMock(text="szia"), MagicMock(text="világ")]
        info = StreamInfo(url=URL, mimetype="text/html", extension=".html", charset="utf-8")
        with patch.object(yc, "YouTubeTranscriptApi", api):
            result = MarkItDown().convert_stream(io.BytesIO(PAGE_HTML), stream_info=info)
        self.assertFalse(result.transcript_blocked)
        self.assertIn("### Transcript\nszia világ", result.markdown)

    def test_converter_does_not_retry_when_blocked(self):
        if not yc.IS_YOUTUBE_TRANSCRIPT_CAPABLE:
            self.skipTest("youtube-transcript-api nincs telepítve")
        operation = MagicMock(side_effect=yc.RequestBlocked("1CFgwfD_xYQ"))
        with patch.object(yc.time, "sleep") as sleep:
            with self.assertRaises(yc.RequestBlocked):
                yc.YouTubeConverter()._retry_operation(operation, retries=3, delay=2)
        operation.assert_called_once()
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
