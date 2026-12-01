import os
import re
import sys
import tempfile
import threading
from typing import BinaryIO, Callable
from .._exceptions import MissingDependencyException

_dependency_exc_info = None
try:
    import whisper
    import torch

    # Ampere (RTX 30xx+) optimalizáció
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    torch.backends.cudnn.benchmark = True

except ImportError:
    _dependency_exc_info = sys.exc_info()

_model_cache: dict = {}

# tqdm sor formátuma: "10%|█░░| 1838/18868 [01:40<11:43, 242.07frames/s]"
_TQDM_RE = re.compile(
    r"(\d+)%.*?(\d+)/(\d+)\s*\[([\d:]+)<([\d:]+),\s*([\d.]+)\s*(?:frames)?/?(?:s|it/s)"
)


class _LineSplitter:
    """Sorokra bontja a beírt szöveget; a tqdm a \r-rel frissített sort is lezártnak veszi."""

    def __init__(self, on_line: Callable[[str], None]):
        self._on_line = on_line
        self._buf = ""

    def feed(self, text: str) -> None:
        self._buf += text
        while True:
            ir = self._buf.find("\r")
            in_ = self._buf.find("\n")
            if ir == -1 and in_ == -1:
                break
            idx = min(x for x in (ir, in_) if x >= 0)
            line = self._buf[:idx]
            self._buf = self._buf[idx + 1 :]
            self._on_line(line)


class _ThreadStderrRouter:
    """Az egész folyamatra egyszer telepített stderr-proxy: mindent átenged az eredetire, és
    minden szál saját sorait csak annak a szálnak a feldolgozójához juttatja.

    Korábban minden átírás lecserélte a sys.stderr-t. Így két egyszerre futó átírás (vagy bármely
    más, stderr-re író szál) összekeveredett, és a később végző átírás a másik proxyját állíthatta
    vissza véglegesen. A Whisper tqdm-sávja az átírást futtató szálon íródik.
    """

    def __init__(self, original):
        self._original = original
        self._splitters: dict[int, _LineSplitter] = {}

    def write(self, text: str):
        written = self._original.write(text) if self._original is not None else len(text)
        splitter = self._splitters.get(threading.get_ident())
        if splitter is not None:
            splitter.feed(text)
        return written

    def flush(self):
        if self._original is not None:
            self._original.flush()

    def __getattr__(self, name):
        return getattr(self._original, name)


_router_lock = threading.Lock()


def _watch_thread_stderr(on_line: Callable[[str], None]) -> _ThreadStderrRouter:
    """A hívó szál stderr-sorai mostantól az on_line-hoz is eljutnak."""
    with _router_lock:
        router = sys.stderr
        if not isinstance(router, _ThreadStderrRouter):
            router = sys.stderr = _ThreadStderrRouter(sys.stderr)
        router._splitters[threading.get_ident()] = _LineSplitter(on_line)
        return router


def _unwatch_thread_stderr(router: _ThreadStderrRouter) -> None:
    """Leveszi a hívó szál feldolgozóját; az utolsó után visszaáll az eredeti stderr."""
    with _router_lock:
        router._splitters.pop(threading.get_ident(), None)
        # ha közben valaki más cserélte le a sys.stderr-t, azt nem írjuk felül
        if not router._splitters and sys.stderr is router:
            sys.stderr = router._original


def _get_model(model_size: str, device: str):
    key = (model_size, device)
    if key not in _model_cache:
        # Only one model stays loaded: switching turbo -> large would otherwise keep both
        # in VRAM and end in CUDA out-of-memory.
        _model_cache.clear()
        if device == "cuda":
            torch.cuda.empty_cache()
        _model_cache[key] = whisper.load_model(model_size, device=device)
    return _model_cache[key]


def transcribe_audio(
    file_stream: BinaryIO,
    *,
    audio_format: str = "wav",
    language: str | None = None,
    model_size: str = "base",
    progress_fn: Callable[[str], None] | None = None,
) -> str:
    if _dependency_exc_info is not None:
        raise MissingDependencyException(
            "Audio transcription requires openai-whisper and torch. "
            "Install with: pip install openai-whisper torch"
        ) from _dependency_exc_info[1].with_traceback(_dependency_exc_info[2])  # type: ignore[union-attr]

    import time as _time

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dev_label = f"CUDA • {torch.cuda.get_device_name(0)}" if device == "cuda" else "CPU"
    print(f"[whisper] device={dev_label}  model={model_size}", flush=True)

    model = _get_model(model_size, device)
    print("[whisper] model loaded, transcribing...", flush=True)

    audio_bytes = file_stream.read()
    suffix = f".{audio_format}"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    def _parse_line(line: str):
        line = line.strip()
        if not line or progress_fn is None:
            return
        m = _TQDM_RE.search(line)
        if m:
            pct, cur, total, elapsed, remaining, fps = m.groups()
            progress_fn(
                f"   ⟳  {pct}%  {cur}/{total}  [{elapsed} < {remaining}  {float(fps):.0f} fr/s]"
            )

    router = _watch_thread_stderr(_parse_line) if progress_fn else None

    t0 = _time.monotonic()
    try:
        result = model.transcribe(
            tmp_path,
            language=language or None,
            fp16=(device == "cuda"),
            verbose=False,
            beam_size=1,
            best_of=1,
            condition_on_previous_text=False,
            temperature=0,
        )
        transcript = (result.get("text") or "").strip()
        elapsed = _time.monotonic() - t0
        lang_det = result.get("language", "?")
        segs = len(result.get("segments", []))
        words = len(transcript.split())
        print(
            f"[whisper] done  {elapsed:.1f}s  language={lang_det}  {segs} segments  {words} words",
            flush=True,
        )
    finally:
        if router is not None:
            _unwatch_thread_stderr(router)
        os.unlink(tmp_path)

    return "[No speech detected]" if not transcript else transcript
