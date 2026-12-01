"""Whisper progress parsing must not swap sys.stderr per transcription (thread safety)."""
import io
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

from markitdown.converters import _transcribe_audio as ta


def tqdm_line(pct: int) -> str:
    return f"{pct}%|██   | {pct * 10}/1000 [00:{pct:02d}<00:30, 242.07frames/s]\r"


def in_thread(target, *args):
    thread = threading.Thread(target=target, args=args)
    thread.start()
    return thread


class StderrRouterTests(unittest.TestCase):
    def setUp(self):
        self.original = io.StringIO()
        patcher = patch.object(sys, "stderr", self.original)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_each_thread_gets_only_its_own_lines(self):
        both_watching = threading.Barrier(2)
        lines = {"a": [], "b": []}

        def work(name):
            router = ta._watch_thread_stderr(lines[name].append)
            both_watching.wait()
            for i in range(3):
                sys.stderr.write(f"{name}{i}\n")
            both_watching.wait()
            ta._unwatch_thread_stderr(router)

        threads = [in_thread(work, "a"), in_thread(work, "b")]
        for thread in threads:
            thread.join()
        self.assertEqual(lines, {"a": ["a0", "a1", "a2"], "b": ["b0", "b1", "b2"]})
        self.assertIs(sys.stderr, self.original)
        for name in ("a0", "b2"):
            self.assertIn(name, self.original.getvalue())  # everything still reaches the console

    def test_other_threads_output_passes_through_untouched(self):
        lines = []
        router = ta._watch_thread_stderr(lines.append)
        in_thread(sys.stderr.write, "from another thread\n").join()
        ta._unwatch_thread_stderr(router)
        self.assertEqual(lines, [])
        self.assertEqual(self.original.getvalue(), "from another thread\n")

    def test_finishing_in_reverse_order_restores_the_real_stderr(self):
        steps = {name: threading.Event() for name in ("a_on", "b_on", "a_off", "a_done", "b_off")}

        def a():
            router = ta._watch_thread_stderr(lambda line: None)
            steps["a_on"].set()
            steps["a_off"].wait()
            ta._unwatch_thread_stderr(router)
            steps["a_done"].set()

        def b():
            steps["a_on"].wait()
            router = ta._watch_thread_stderr(lambda line: None)
            steps["b_on"].set()
            steps["b_off"].wait()
            ta._unwatch_thread_stderr(router)

        threads = [in_thread(a), in_thread(b)]
        steps["b_on"].wait()
        steps["a_off"].set()  # the first one finishes first...
        steps["a_done"].wait()
        self.assertIsInstance(sys.stderr, ta._ThreadStderrRouter)  # ...b still needs it
        steps["b_off"].set()
        for thread in threads:
            thread.join()
        self.assertIs(sys.stderr, self.original)

    def test_a_stderr_replaced_meanwhile_is_left_alone(self):
        router = ta._watch_thread_stderr(lambda line: None)
        foreign = io.StringIO()
        sys.stderr = foreign
        ta._unwatch_thread_stderr(router)
        self.assertIs(sys.stderr, foreign)
        self.assertEqual(router._splitters, {})


class TranscribeProgressTests(unittest.TestCase):
    def setUp(self):
        self.original = io.StringIO()
        torch = MagicMock()
        torch.cuda.is_available.return_value = False
        for patcher in (patch.object(sys, "stderr", self.original),
                        patch.object(ta, "_dependency_exc_info", None),
                        patch.object(ta, "torch", torch, create=True),
                        patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_parallel_transcriptions_report_their_own_progress(self):
        overlap = threading.Barrier(2)

        def model_for(pct):
            def transcribe(path, **kwargs):
                overlap.wait()  # both are inside model.transcribe at the same time
                sys.stderr.write(tqdm_line(pct))
                overlap.wait()
                return {"text": f"text {pct}", "segments": []}
            return MagicMock(transcribe=transcribe)

        models = {"small": model_for(10), "large": model_for(90)}
        progress = {"small": [], "large": []}
        results = {}

        def run(size):
            results[size] = ta.transcribe_audio(io.BytesIO(b"audio"), model_size=size,
                                                progress_fn=progress[size].append)

        with patch.object(ta, "_get_model", side_effect=lambda size, device: models[size]):
            threads = [in_thread(run, "small"), in_thread(run, "large")]
            for thread in threads:
                thread.join()

        self.assertEqual(results, {"small": "text 10", "large": "text 90"})
        self.assertEqual(len(progress["small"]), 1)
        self.assertIn("10%", progress["small"][0])
        self.assertEqual(len(progress["large"]), 1)
        self.assertIn("90%", progress["large"][0])
        self.assertIs(sys.stderr, self.original)

    def test_stderr_is_restored_when_transcription_fails(self):
        model = MagicMock()
        model.transcribe.side_effect = RuntimeError("CUDA out of memory")
        with patch.object(ta, "_get_model", return_value=model):
            with self.assertRaises(RuntimeError):
                ta.transcribe_audio(io.BytesIO(b"audio"), progress_fn=lambda line: None)
        self.assertIs(sys.stderr, self.original)


if __name__ == "__main__":
    unittest.main()
