import logging
import os
import re
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog
from pathlib import Path
from urllib.parse import urlparse

local_appdata = os.environ.get("LOCALAPPDATA", "")
FFMPEG_BIN = str(
    Path(local_appdata) / "Microsoft" / "WinGet" / "Packages" /
    "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe" / "ffmpeg-8.1.1-full_build" / "bin"
)
# Csak létező, abszolút mappát teszünk a PATH elejére: LOCALAPPDATA nélkül a fenti út
# relatív lenne, és a PATH-ba került relatív mappa az aktuális könyvtárból futtatna programot.
_path_entries = os.environ.get("PATH", "").split(os.pathsep)
if local_appdata and Path(FFMPEG_BIN).is_dir() and FFMPEG_BIN not in _path_entries:
    os.environ["PATH"] = os.pathsep.join([FFMPEG_BIN, *filter(None, _path_entries)])

import flet as ft
from markitdown import MarkItDown
from markitdown.converters._url_utils import fetch_public_url, youtube_video_id
from markitdown.converters._youtube_converter import IS_YOUTUBE_TRANSCRIPT_CAPABLE
from makethemd.facebook_audio import convert_to_mp3, download_facebook_audio, is_facebook_url
from makethemd.i18n import LANGUAGES, get_language, set_language, t, tn
from makethemd.output_utils import (
    FAILED_LINKS_NAME, apply_saved_language, choose_output_path, confirm_overwrite_links, read_failed_links,
    record_link_result, load_settings, save_settings, saved_output_dir,
)
from makethemd.ocr.ocr_utils import OCR_EXTENSIONS, convert_file_with_ocr, ensure_ocr_environment
from makethemd.paths import ASSETS_DIR, OUTPUT_DIR

apply_saved_language()

# Importok után állítjuk be, hogy a pdfminer saját setLevel-jeit felülírjuk
logging.getLogger("pdfminer").setLevel(logging.ERROR)
logging.getLogger("pdfminer").propagate = False

# a projekt gyökeréhez kötött abszolút út, így nem függ attól, honnan indul a program
OUTPUT = OUTPUT_DIR
OUTPUT.mkdir(exist_ok=True)

# Monokai Ristretto
BG       = "#2c2525"   # fő háttér
BG_DARK  = "#211c1c"   # mélyebb háttér (mezők, napló)
SURFACE  = "#332b2b"   # kártyák háttere (BG és BG_DARK között)
BORDER   = "#403838"   # keret, elválasztó
FG       = "#fce2be"   # szöveg, elsődleges szín
FG_DIM   = "#a89080"   # halványabb szöveg
GREEN    = "#a8c373"
RED      = "#f26d78"
YELLOW   = "#e8b057"
CYAN     = "#7fd8b4"

def filetypes() -> list[tuple[str, str]]:
    return [
        (t("ft_all_supported"), "*.pdf *.docx *.doc *.xlsx *.xls *.pptx *.html *.htm "
                                "*.csv *.json *.xml *.epub *.ipynb *.msg "
                                "*.azw3 *.mobi *.fb2 "
                                "*.png *.jpg *.jpeg *.gif *.bmp *.webp "
                                "*.mp3 *.wav *.m4a *.mp4 *.zip"),
        ("PDF", "*.pdf"),
        ("Word", "*.docx *.doc"),
        ("Excel", "*.xlsx *.xls"),
        ("PowerPoint", "*.pptx"),
        (t("ft_ebook"), "*.azw3 *.mobi *.fb2"),
    ]

# Whisperrel átírt fájlok (az .mp4 hangsávját is a markitdown AudioConverter-e kezeli)
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".mp4"}


def open_file_dialog() -> list[Path]:
    result: list[Path] = []

    def _pick():
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        paths = filedialog.askopenfilenames(filetypes=filetypes(), title=t("dlg_pick_files"))
        root.destroy()
        result.extend(Path(p) for p in paths)

    worker = threading.Thread(target=_pick)
    worker.start()
    worker.join()
    return result


def open_folder_dialog() -> Path | None:
    result: list[Path] = []

    def _pick():
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title=t("dlg_output_folder"))
        root.destroy()
        if path:
            result.append(Path(path))

    worker = threading.Thread(target=_pick)
    worker.start()
    worker.join()
    return result[0] if result else None


def open_txt_dialog() -> Path | None:
    result: list[Path] = []

    def _pick():
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            filetypes=[(t("ft_text_file"), "*.txt"), (t("ft_all_files"), "*.*")],
            title=t("dlg_link_list"),
        )
        root.destroy()
        if path:
            result.append(Path(path))

    worker = threading.Thread(target=_pick)
    worker.start()
    worker.join()
    return result[0] if result else None


# Ezeknél a sima HTML-letöltés nem ad használható tartalmat (JS-oldal / 403),
# ezért yt-dlp-vel letöltjük a hangot és Whisperrel írjuk át.
YT_DLP_SITES = (
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "twitter.com",
    "x.com",
)


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    """A host maga a domain vagy annak aldomainje (pl. m.youtube.com)."""
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def is_media_site(url: str) -> bool:
    return _host_matches((urlparse(url).hostname or "").lower(), YT_DLP_SITES)


def has_caption_track(url: str) -> bool:
    """Az Instagram nem ad ki feliratsávot, ott a felirat-lekérés csak egy felesleges kérés."""
    return not _host_matches((urlparse(url).hostname or "").lower(), ("instagram.com",))


def screen_work_area() -> tuple[int, int, int, int] | None:
    """A tálca/panelek nélküli képernyőterület (bal, felső, szélesség, magasság), vagy None."""
    try:
        if os.name == "nt":
            return _windows_work_area()
        return _x11_work_area()
    except Exception:
        return None


def _windows_work_area() -> tuple[int, int, int, int] | None:
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return None


def _x11_work_area() -> tuple[int, int, int, int] | None:
    """Linuxon a _NET_WORKAREA (felső sáv és dock nélkül). A GNOME Wayland alatt is
    közzéteszi az Xwayland gyökérablakán, így új függőség nélkül olvasható."""
    import ctypes
    import ctypes.util
    from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_ulong, c_void_p

    library = ctypes.util.find_library("X11")
    if not library or not os.environ.get("DISPLAY"):
        return None
    x11 = ctypes.CDLL(library)
    x11.XOpenDisplay.restype = c_void_p
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XDefaultRootWindow.restype = c_ulong
    x11.XDefaultRootWindow.argtypes = [c_void_p]
    x11.XInternAtom.restype = c_ulong
    x11.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
    x11.XGetWindowProperty.argtypes = [
        c_void_p, c_ulong, c_ulong, c_long, c_long, c_int, c_ulong,
        POINTER(c_ulong), POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong), POINTER(POINTER(c_ulong)),
    ]
    x11.XFree.argtypes = [c_void_p]
    x11.XCloseDisplay.argtypes = [c_void_p]

    display = x11.XOpenDisplay(None)
    if not display:
        return None
    try:
        atom = x11.XInternAtom(display, b"_NET_WORKAREA", True)
        if not atom:
            return None
        actual_type, actual_format = c_ulong(), c_int()
        count, remaining = c_ulong(), c_ulong()
        data = POINTER(c_ulong)()
        status = x11.XGetWindowProperty(
            display, x11.XDefaultRootWindow(display), atom, 0, 4, False, 6,  # 6 = XA_CARDINAL
            byref(actual_type), byref(actual_format), byref(count), byref(remaining), byref(data),
        )
        if status != 0 or not data:
            return None
        try:
            # 32 bites formátumnál az elemek C long-ok; az első négy az aktuális munkaasztalé
            if actual_format.value != 32 or count.value < 4:
                return None
            return tuple(int(data[i]) for i in range(4))
        finally:
            x11.XFree(data)
    finally:
        x11.XCloseDisplay(display)


def invisible_bottom_border() -> int:
    """A Windows-ablak alsó, láthatatlan átméretező kerete (100%-on 7 px).

    Felül nincs ilyen, alul viszont enélkül rés maradna a tálca fölött. A keret
    (SM_CYSIZEFRAME + SM_CXPADDEDBORDER) legkülső pixele a látható szegélyvonal.
    """
    try:
        import ctypes

        metrics = ctypes.windll.user32.GetSystemMetrics
        return max(metrics(33) + metrics(92) - 1, 0)
    except Exception:
        return 0


def has_real_transcript(text: str) -> bool:
    """A leírás vagy egy üres átirat-fejléc nem számít kész átiratnak."""
    return any(match.group(1).strip() for match in re.finditer(
        r"^### (?:Transcript|Audio Transcript|Felirat):?[^\S\n]*\n(.*?)(?=^#{1,3} |\Z)",
        text, re.MULTILINE | re.DOTALL,
    ))


def output_has_transcript(path: Path) -> bool:
    try:
        return has_real_transcript(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return False


YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def is_youtube_url(url: str) -> bool:
    # pontos domain-egyezés (mint az is_media_site-nál): a "notyoutube.com" vagy
    # "youtube.com.example.org" nem számít YouTube-nak
    return _host_matches((urlparse(url).hostname or "").lower(), YOUTUBE_HOSTS)


class TranscriptMissingError(RuntimeError):
    """YouTube-videó, amihez nem készült átirat.

    A `candidate` a Whisper-átíráshoz szükséges adatokat tartalmazza
    (url, cím, hossz mp-ben), vagy None, ha a videó le sem tölthető.
    A `blocked` jelzi, hogy a YouTube letiltotta az IP-t a felirat-API-n.
    """

    def __init__(self, message: str, candidate: dict | None = None, blocked: bool = False):
        super().__init__(message)
        self.candidate = candidate
        self.blocked = blocked


# YouTube-videók között ennyi mp szünet, hogy nagy listánál se jöjjön IP-tiltás
YOUTUBE_PAUSE_S = 4.0


# Minden yt-dlp híváshoz. A YouTube a médiacímeket JS-kihívással védi: futtató nélkül 403-at
# ad a letöltésre. A yt-dlp alapból csak a Denót keresi, ezért a Node-ot is engedélyezzük
# (a nem telepített futtatót kihagyja). A színkódok ne kerüljenek a naplóba ([0;31mERROR).
YTDLP_BASE_OPTS = {"js_runtimes": {"deno": {}, "node": {}}, "color": "no_color"}

# Elavult letöltőre utaló hibák (nem IP-tiltás): ilyenkor a következő indításkor frissítünk.
_OUTDATED_HINTS = ("HTTP Error 403", "Unable to extract", "nsig extraction failed",
                   "Requested format is not available", "Signature extraction failed")


def flag_update_if_outdated(ex: Exception) -> bool:
    """Ha a hiba elavult yt-dlp-re utal, kéri a frissítést a következő indításra.

    True, ha most kérte először (ilyenkor a hívó egyszer jelez a naplóban).
    """
    if not any(hint in str(ex) for hint in _OUTDATED_HINTS) or load_settings().get("force_update"):
        return False
    save_settings(force_update=True)
    return True


def probe_media_info(url: str) -> dict | None:
    """yt-dlp metaadat-lekérés letöltés nélkül (cím, hossz, felirat-elérhetőség)."""
    try:
        import yt_dlp

        opts = {**YTDLP_BASE_OPTS, "quiet": True, "no_warnings": True, "skip_download": True}
        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore[arg-type]
            return ydl.extract_info(url, download=False)
    except Exception:
        return None


def whisper_transcript_body(md_text: str) -> str:
    """A markitdown hang-kimenetéből kiszedi a puszta átiratot.

    A konverter a `### Audio Transcript:` elé exiftool-metaadatokat is írhat
    (Title, Artist, …); azok a letöltött fájl adatai, nem a videóé, ezért eldobjuk.
    """
    marker = "### Audio Transcript:"
    if marker in md_text:
        return md_text.split(marker, 1)[1].strip()
    return md_text.strip()


def _iso8601_duration(seconds: float) -> str:
    """Másodperc → ISO-8601 időtartam (PT21M41S), ahogy a markitdown kimenetében szerepel."""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"PT{h}H{m}M{s}S" if h else f"PT{m}M{s}S"


def youtube_metadata_markdown(meta: dict) -> str:
    """A markitdown YouTube-kimenetével egyező fejléc (cím, metaadatok, leírás).

    Üres stringet ad, ha nincs használható metaadat – ilyenkor a hívó
    változatlanul, csak az átirattal menti a fájlt.
    """
    title = meta.get("title")
    if not title or title == meta.get("url"):
        return ""
    text = f"# YouTube\n\n## {title}\n"
    stats = ""
    if meta.get("view_count"):
        stats += f"- **Views:** {meta['view_count']}\n"
    if meta.get("tags"):
        stats += f"- **Keywords:** {','.join(meta['tags'])}\n"
    if meta.get("duration"):
        stats += f"- **Runtime:** {_iso8601_duration(meta['duration'])}\n"
    if stats:
        text += f"\n### Video Metadata\n{stats}"
    if meta.get("description"):
        text += f"\n### Description\n{meta['description']}\n"
    return text


def ensure_real_transcript(url: str, text: str, blocked: bool = False) -> None:
    """YouTube-linkeknél ellenőrzi, hogy tényleg készült-e átirat.

    A markitdown, ha nem éri el a feliratot, átirat nélküli szöveget ad vissza, és azt
    "sikeres" kimenetként kezeli. Ilyenkor TranscriptMissingError-t dobunk, hogy ne szülessen
    félrevezető, üres .md fájl. A `blocked` a YouTube-konverter jelzése arról, hogy a felirat-API
    ténylegesen letiltotta a kérést (RequestBlocked); a többi okot yt-dlp-vel derítjük ki.
    """
    if not is_youtube_url(url) or "### Transcript" in text:
        return
    info = probe_media_info(url)
    if info is None:
        raise TranscriptMissingError(t("err_captions_blocked" if blocked else "err_no_info"), blocked=blocked)
    candidate = {
        "url": url,
        "title": info.get("title") or url,
        "duration": info.get("duration"),
        "view_count": info.get("view_count"),
        "tags": info.get("tags") or [],
        "description": info.get("description") or "",
    }
    if blocked:
        raise TranscriptMissingError(t("err_captions_blocked"), candidate, blocked=True)
    if not (info.get("subtitles") or info.get("automatic_captions")):
        raise TranscriptMissingError(t("err_no_captions"), candidate)
    if not IS_YOUTUBE_TRANSCRIPT_CAPABLE:
        # a csomag nélkül a felirat-API-t meg sem hívtuk
        raise TranscriptMissingError(t("err_transcript_lib_missing"), candidate)
    # van felirat, az API nem tiltott le, mégsem jött meg (pl. a kért nyelv vagy a fordítás hibája)
    raise TranscriptMissingError(t("err_transcript_fetch_failed"), candidate)


def _safe_name_part(value: str, limit: int) -> str:
    """Fájlnévben biztonságos rész: csak [A-Za-z0-9._-], pont-sorozat (`..`) nélkül.

    Az URL-ből jövő szöveg nem tartalmazhat útvonal-elválasztót (`/`, `\\`), meghajtó-
    vagy ADS-jelölőt (`:`) és `..`-t, különben a kimeneti mappán kívülre írnánk.
    """
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    value = re.sub(r"\.{2,}", "_", value).strip("._")
    return value[:limit]


def url_to_basename(url: str) -> str:
    """Stabil, sorszám nélküli alapnevet képez egy URL-ből (kiterjesztés nélkül).

    Ugyanaz az URL mindig ugyanazt adja, így újrafuttatáskor felismerhető a kész fájl.
    Az eredmény mindig egyetlen, biztonságos fájlnév-komponens.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if is_youtube_url(url):
        # ugyanaz az ID watch?v=, youtu.be/, /shorts/ és /live/ alakból (a konverterrel közös logika)
        video_id = youtube_video_id(url) or parsed.path.strip("/").split("/")[-1]
        return "youtube_" + (_safe_name_part(video_id, 16) or "video")
    if _host_matches(host, ("tiktok.com",)):
        m = re.search(r"/video/(\d+)", parsed.path)
        return "tiktok_" + (m.group(1) if m else _safe_name_part(parsed.path, 24) or "video")
    return _safe_name_part(host + parsed.path, 80) or "link"


def parse_link_list(text: str) -> list[str]:
    """Linklista-mező → URL-ek (üres és #-kal kezdődő sorok nélkül)."""
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def existing_output(out_dir: Path, url: str) -> Path | None:
    """A linkhez tartozó kész kimenet a mappában (Facebooknál csak valódi átirattal), ha van."""
    name = url_to_basename(url)
    paths = [out_dir / f"{name}.md", *sorted(out_dir.glob(f"???_{name}.md"))]
    return next((path for path in paths
                 if path.exists() and (not is_facebook_url(url) or output_has_transcript(path))), None)


def _download_media_with_ytdlp(url: str, tmpdir: str) -> Path:
    """yt-dlp-vel letölti a videót (hanggal) a tmpdir-be, és visszaadja az útvonalat.

    A Whisper az ffmpeg-en keresztül a videófájlból is kinyeri a hangot, ezért nem
    konvertálunk külön audióvá. A formátum-string a TikTok 'download' (vízjelmentes,
    hangos) változatát preferálja; más oldalakon a bestaudio/best lép életbe.
    """
    import yt_dlp

    ydl_opts = {
        **YTDLP_BASE_OPTS,
        "format": "download/bestaudio/best",
        "outtmpl": str(Path(tmpdir) / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    if Path(FFMPEG_BIN).is_dir():
        ydl_opts["ffmpeg_location"] = FFMPEG_BIN
    # a YouTube néha átmeneti 403-at ad a médialetöltésre → egyszer újrapróbáljuk
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:  # type: ignore[arg-type]
                info = ydl.extract_info(url, download=True)
                if not isinstance(info, dict):
                    raise RuntimeError(t("err_no_media"))
                filename = ydl.prepare_filename(info)
            break
        except Exception as ex:
            last_err = ex
            if attempt == 0:
                time.sleep(3)
    else:
        raise last_err  # type: ignore[misc]

    downloads = info.get("requested_downloads") or []
    if downloads and downloads[0].get("filepath"):
        path = Path(downloads[0]["filepath"])
    else:
        path = Path(info.get("filepath") or info.get("_filename") or filename)
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(t("err_media_missing"))

    # A markitdown csak .mp3/.m4a/.mp4/.wav kiterjesztést fogad el; a whisper/ffmpeg a
    # tényleges tartalom alapján dekódol, így a kiterjesztés átnevezése ártalmatlan.
    if path.suffix.lower() not in {".mp3", ".m4a", ".mp4", ".wav"}:
        renamed = path.with_suffix(".mp4")
        path.rename(renamed)
        path = renamed
    return path


def download_media_audio(url: str, tmpdir: str, progress_fn=None) -> Path:
    """Facebooknál valódi MP3-at ad; yt-dlp-hiba esetén ingyenes FDOWN-t használ."""
    if not is_facebook_url(url):
        return _download_media_with_ytdlp(url, tmpdir)
    try:
        source = _download_media_with_ytdlp(url, tmpdir)
        if progress_fn:
            progress_fn(t("prog_fb_to_mp3"))
        return convert_to_mp3(source, Path(tmpdir) / "facebook_audio.mp3", FFMPEG_BIN)
    except Exception as ex:
        logging.getLogger(__name__).info("Facebook yt-dlp letöltés sikertelen: %s", ex)
        if progress_fn:
            progress_fn(t("prog_fdown_fallback"))
        return download_facebook_audio(
            url, tmpdir, ffmpeg_location=FFMPEG_BIN, progress_fn=progress_fn,
        )


def _subtitle_to_text(data: str) -> str:
    """VTT vagy SRT felirat → sima szöveg (időbélyegek, sorszámok, tagek nélkül)."""
    out: list[str] = []
    for raw in data.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "WEBVTT" or "-->" in line or line.isdigit():
            continue
        if line.startswith(("NOTE", "Kind:", "Language:")):
            continue
        line = re.sub(r"<[^>]+>", "", line).strip()  # <00:00:00.000>, <c> stb.
        if not line:
            continue
        if out and out[-1] == line:  # egymás utáni duplikátumok kiszűrése (auto-felirat)
            continue
        out.append(line)
    return "\n".join(out).strip()


# A yt-dlp parancssori megfelelői a YTDLP_BASE_OPTS-nak (a konfigfájlokat a Python-API sem olvassa).
_YTDLP_CLI_BASE = ["--ignore-config", "--color", "no_color", "--js-runtimes", "deno", "--js-runtimes", "node"]
_YTDLP_DUMP_TIMEOUT_S = 120


def _ytdlp_page_dumps(url: str) -> str:
    """A yt-dlp által az URL feldolgozása közben letöltött oldalak szövege, összefűzve.

    A write_pages a munkakönyvtárba írja a .dump fájlokat, és ennek nincs útvonal-beállítása.
    Ezért a yt-dlp külön folyamatban fut, a munkakönyvtára egy ideiglenes mappa: az os.chdir
    az egész programra hatna, és egy közben futó másik szál relatív útjai is elcsúsznának.
    A kilépési kód nem számít: a mentett oldalak hiba esetén is használhatók.
    """
    with tempfile.TemporaryDirectory(prefix="ttsub_") as dump_dir:
        subprocess.run(
            [sys.executable, "-m", "yt_dlp", *_YTDLP_CLI_BASE, "--quiet", "--no-warnings",
             "--skip-download", "--write-pages", "--", url],
            cwd=dump_dir, capture_output=True, timeout=_YTDLP_DUMP_TIMEOUT_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "\n".join(path.read_text(encoding="utf-8", errors="ignore")
                         for path in sorted(Path(dump_dir).glob("*.dump")))


def _tiktok_caption_text(url: str, lang: str | None) -> str | None:
    """TikTok auto-generált feliratát szedi le (Whisper nélkül), a yt-tól megszokott módon.

    A TikTok bot-védelme miatt a sima HTML-kérés csak egy üres oldalt ad vissza, ezért a
    yt-dlp extraktorával (write_pages) töltjük le a valódi oldalt, amibe a TikTok beágyazza a
    `subtitleInfos` mezőt; abból kinyerjük a webvtt felirat URL-jét, letöltjük és szöveggé alakítjuk.
    """
    import json as _json

    html = _ytdlp_page_dumps(url)
    m = re.search(r'"subtitleInfos":(\[[^\]]*\])', html)
    if not m:
        return None
    try:
        infos = _json.loads(m.group(1))  # a / escape-eket a json.loads feloldja
    except _json.JSONDecodeError:
        return None
    infos = [s for s in infos if s.get("Url") and s.get("Format") == "webvtt"]
    if not infos:
        return None

    # nyelvkód: a felület 2 betűs ISO-639-1-et használ, a TikTok 3 betűset (eng/hun/...)
    lang3 = {"hu": "hun", "en": "eng", "de": "deu", "fr": "fra", "es": "spa", "ru": "rus"}
    chosen = None
    if lang:
        target = lang3.get(lang, lang).lower()
        cands = [s for s in infos if s.get("LanguageCodeName", "").lower().startswith(target)]
        # kért nyelven belül az eredeti (ASR) előny a gépi fordítással (MT) szemben
        chosen = next((s for s in cands if s.get("Source") == "ASR"), None) or (cands[0] if cands else None)
    if chosen is None:
        # eredeti beszéd átirata, különben az első elérhető
        chosen = next((s for s in infos if s.get("Source") == "ASR"), None) or infos[0]

    # a TikTok-oldalból jövő cím: csak nyilvános https host (lásd fetch_public_url)
    resp = fetch_public_url(
        chosen["Url"],
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.tiktok.com/"},
        timeout=20,
    )
    resp.raise_for_status()
    return _subtitle_to_text(resp.text) or None


def _generic_captions(url: str, lang: str | None) -> str | None:
    """Általános felirat-lekérés yt-dlp subtitles/automatic_captions alapján (nem TikTok)."""
    import yt_dlp

    probe_opts = {**YTDLP_BASE_OPTS, "quiet": True, "no_warnings": True, "skip_download": True}
    with yt_dlp.YoutubeDL(probe_opts) as ydl:  # type: ignore[arg-type]
        info = ydl.extract_info(url, download=False)

    subs = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    if not subs and not auto:
        return None

    def _pick(tracks: dict):
        if not tracks:
            return None
        for want in ([lang] if lang else []) + ["en"]:
            if want in tracks:
                return tracks[want]
        return next(iter(tracks.values()), None)  # bármelyik elérhető nyelv

    entries = _pick(subs) or _pick(auto)  # kézi felirat előny az auto-val szemben
    if not entries:
        return None

    chosen = None
    for ext in ("vtt", "srt"):
        chosen = next((e for e in entries if e.get("ext") == ext and e.get("url")), None)
        if chosen:
            break
    if chosen is None:
        return None  # csak ismeretlen formátum van → inkább Whisper

    # az oldal adataiból (yt-dlp) jövő cím: csak nyilvános https host
    resp = fetch_public_url(chosen["url"], timeout=20)
    resp.raise_for_status()
    return _subtitle_to_text(resp.text) or None


def fetch_media_captions(url: str, lang: str | None) -> str | None:
    """Megpróbálja leszedni a KÉSZ feliratot (Whisper nélkül, gyors).

    Sima szöveget ad vissza, vagy None-t, ha nincs felirat → a hívó Whisperre vált.
    Bármilyen hiba esetén None (a Whisper-tartalék úgyis lefut).
    """
    try:
        if _host_matches((urlparse(url).hostname or "").lower(), ("tiktok.com",)):
            return _tiktok_caption_text(url, lang)
        return _generic_captions(url, lang)
    except Exception:
        return None


def convert_link(md, url: str, lang: str | None, model: str = "turbo", progress_fn=None) -> tuple[str, str]:
    """Az egyedi URL és a linklista közös felirat-/Whisper-útvonala."""
    if not is_media_site(url):
        result = md.convert(url)
        text = result.text_content
        ensure_real_transcript(url, text, blocked=getattr(result, "transcript_blocked", False))
        return text, ""

    facebook = is_facebook_url(url)
    header = ""
    if progress_fn:
        progress_fn(t("prog_captions"))
    if facebook:
        try:
            header = md.convert(url).text_content
        except Exception:
            pass  # A HTML-oldal hibája mellett a hang még letölthető lehet.
        if header.startswith("# Facebook\n"):
            if has_real_transcript(header):
                return header, " " + t("method_captions")
        else:
            header = f"# Facebook\n\n- **Source:** {url}\n"

    captions = fetch_media_captions(url, lang) if has_caption_track(url) else None
    if captions:
        text = f"{header.rstrip()}\n\n### Transcript\n{captions}\n" if facebook else f"### Transcript\n{captions}\n"
        return text, " " + t("method_captions")

    if progress_fn:
        progress_fn(t("prog_no_captions"))
    with tempfile.TemporaryDirectory(prefix="mtd_") as tmpdir:
        audio_path = download_media_audio(url, tmpdir, progress_fn=progress_fn)
        result = md.convert(
            str(audio_path), whisper_language=lang, whisper_model=model,
            whisper_progress_fn=progress_fn,
        )
        text = result.text_content
        if not has_real_transcript(text):
            raise RuntimeError(t("err_no_transcript"))
        if facebook:
            text = f"{header.rstrip()}\n\n### Transcript\n{whisper_transcript_body(text)}\n"
        return text, " " + t("method_whisper")


def main(page: ft.Page, restore: dict | None = None):
    """A teljes felület; nyelvváltáskor `restore`-ral újraépül (fájlok, linkek, napló megmarad)."""
    page.title = "MakeThemd"
    if not restore:
        page.window.width = 770
        # függőlegesen a képernyő tetejétől a tálcáig ér, így a napló is kifér
        area = screen_work_area()
        if area:
            page.window.top = area[1]
            page.window.height = area[3] + invisible_bottom_border()
        else:
            page.window.height = 900
    page.bgcolor = BG
    page.padding = 24
    page.spacing = 16
    page.horizontal_alignment = ft.CrossAxisAlignment.STRETCH

    md = restore["md"] if restore else MarkItDown()
    selected_files: list[Path] = []
    # újraindítás után is az utoljára választott mappába ment (és ott keresi a kész fájlokat)
    current_output: list[Path] = [saved_output_dir(OUTPUT)]

    border_style = ft.Border(
        left=ft.BorderSide(1, BORDER),
        right=ft.BorderSide(1, BORDER),
        top=ft.BorderSide(1, BORDER),
        bottom=ft.BorderSide(1, BORDER),
    )

    # Betűméretek: 12 (címke, súgó) · 14 (törzs, gomb) · 18 (cím). Naplósor: 13 monospace.
    # Vezérlők magassága: 40 (gomb, mező) · 48 (Konvertálás).
    btn_style = ft.ButtonStyle(
        bgcolor=BG,
        color=FG,
        side=ft.BorderSide(1, "#6b5f5a"),
        shape=ft.RoundedRectangleBorder(radius=10),
        padding=ft.Padding(left=16, right=16, top=0, bottom=0),
        text_style=ft.TextStyle(size=14, weight=ft.FontWeight.W_600),
    )

    convert_btn_style = ft.ButtonStyle(
        bgcolor=CYAN,
        color=BG_DARK,
        shape=ft.RoundedRectangleBorder(radius=10),
        padding=ft.Padding(left=28, right=28, top=0, bottom=0),
        text_style=ft.TextStyle(size=15, weight=ft.FontWeight.W_700),
    )

    def mk_btn(label: str, icon, on_click, style=None, height: int = 40) -> ft.Button:
        return ft.Button(label, icon=icon, style=style or btn_style, on_click=on_click, height=height)

    def section_label(text: str) -> ft.Text:
        return ft.Text(text.upper(), size=12, weight=ft.FontWeight.W_600, color=FG_DIM)

    def card(*controls: ft.Control) -> ft.Container:
        return ft.Container(
            content=ft.Column(list(controls), spacing=16,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            bgcolor=SURFACE,
            border=border_style,
            border_radius=14,
            padding=20,
        )

    status_log = ft.ListView(expand=True, spacing=4, auto_scroll=True)

    try:
        import torch as _torch
        _cuda = _torch.cuda.is_available()
        _device_name = _torch.cuda.get_device_name(0) if _cuda else "CPU"
    except ImportError:
        _cuda = False
        _device_name = t("device_no_whisper")

    device_text = f"CUDA  •  {_device_name}" if _cuda else _device_name
    # a maradék helyet tölti ki; hosszú GPU-névnél „…”, a teljes név tooltipben
    device_label = ft.Container(
        content=ft.Text(
            device_text,
            size=11,
            color=GREEN if _cuda else FG_DIM,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        ),
        expand=True,
        tooltip=device_text,
    )

    language_dd = ft.Dropdown(
        label=t("audio_language"),
        value="hu",
        width=160,
        bgcolor=BG_DARK,
        border_color=BORDER,
        focused_border_color=FG,
        color=FG,
        label_style=ft.TextStyle(color=FG_DIM),
        options=[
            ft.dropdown.Option("hu", "Magyar"),
            ft.dropdown.Option("en", "English"),
            ft.dropdown.Option("de", "Deutsch"),
            ft.dropdown.Option("fr", "Français"),
            ft.dropdown.Option("es", "Español"),
            ft.dropdown.Option("ru", "Русский"),
            ft.dropdown.Option(key="auto", text=t("auto_detect")),
        ],
    )

    # a modellnevek oszlopba igazítva: "tiny   — …", "medium — …"
    if _cuda:
        model_options = [ft.dropdown.Option(m, f"{m:<6} — {t(f'model_{m}_gpu')}")
                         for m in ("tiny", "base", "small", "medium", "turbo", "large")]
    else:
        model_options = [ft.dropdown.Option(m, f"{m:<5} — {t(f'model_{m}_cpu')}")
                         for m in ("tiny", "base", "small", "turbo")]

    model_dd = ft.Dropdown(
        label=t("whisper_model"),
        value="turbo",
        width=300,
        bgcolor=BG_DARK,
        border_color=BORDER,
        focused_border_color=FG,
        color=FG,
        label_style=ft.TextStyle(color=FG_DIM),
        options=model_options,
    )

    ocr_checkbox = ft.Checkbox(
        label=t("ocr_label"),
        value=False,
        active_color=CYAN,
        check_color=BG_DARK,
        label_style=ft.TextStyle(color=FG, size=14),
    )
    ocr_progress_title = ft.Text("", size=13, color=FG, weight=ft.FontWeight.W_600)
    ocr_progress_label = ft.Text("", size=12, color=FG_DIM)
    ocr_progress_bar = ft.ProgressBar(value=None, color=CYAN, bgcolor=BG_DARK, height=6)
    ocr_progress_panel = ft.Container(
        content=ft.Column([ocr_progress_title, ocr_progress_label, ocr_progress_bar], spacing=8),
        visible=False,
    )
    link_count_label = ft.Text("", size=12, color=FG_DIM)

    def update_link_count(_e=None):
        active = parse_link_list(links_field.value or "")
        link_count_label.value = tn("links_loaded", len(active)) if active else ""
        # YouTube is számít: felirat híján a batch végén Whisper-átírás ajánlható fel
        has_media_link = any(is_media_site(ln) or is_youtube_url(ln) for ln in active)
        has_audio_file = any(f.suffix.lower() in AUDIO_EXTENSIONS for f in selected_files)
        audio_settings_row.visible = has_audio_file or has_media_link
        page.update()

    links_field = ft.TextField(
        hint_text=t("links_hint"),
        multiline=True,
        min_lines=3,
        max_lines=6,
        expand=True,
        border_radius=10,
        bgcolor=BG_DARK,
        border_color="#6b5f5a",
        focused_border_color=CYAN,
        color=FG,
        text_size=14,
        content_padding=ft.Padding(left=16, right=16, top=14, bottom=14),
        hint_style=ft.TextStyle(color="#968b85", size=14),
        cursor_color=FG,
        on_change=update_link_count,
    )

    def load_links(e):
        path = open_txt_dialog()
        if not path:
            return
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = path.read_text(encoding="latin-1")
        existing = (links_field.value or "").strip()
        links_field.value = (existing + "\n" + content).strip() if existing else content.strip()
        update_link_count()

    def clear_links(e):
        links_field.value = ""
        update_link_count()

    def refresh_retry_button():
        n = len(read_failed_links(current_output[0]))
        retry_btn.content = t("btn_retry_n", n=n) if n else t("btn_retry")
        retry_btn.disabled = n == 0

    def load_failed_links(e):
        failed = read_failed_links(current_output[0])
        refresh_retry_button()
        if not failed:
            update_link_count()
            return
        links_field.value = "\n".join(failed)
        update_link_count()
        log(tn("log_retry_loaded", len(failed), name=FAILED_LINKS_NAME), CYAN)

    retry_btn = ft.Button(
        t("btn_retry"),
        icon=ft.Icons.REPLAY,
        style=btn_style,
        height=40,
        tooltip=t("retry_tip", name=FAILED_LINKS_NAME),
        on_click=load_failed_links,
    )
    refresh_retry_button()

    tags_row = ft.Row(wrap=True, spacing=6, run_spacing=6)
    files_tags_container = ft.Container(
        content=tags_row,
        visible=False,
        padding=ft.Padding(left=0, right=0, top=6, bottom=0),
    )

    audio_settings_row = ft.Row(
        [language_dd, model_dd, device_label],
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        visible=False,
    )

    eta_column = ft.Column(controls=[], spacing=2, tight=True)
    eta_container = ft.Container(
        content=eta_column,
        visible=False,
        padding=ft.Padding(left=0, right=0, top=4, bottom=0),
    )

    def safe_update():
        try:
            page.update()
        except Exception:
            pass

    def log(msg: str, color=FG):
        status_log.controls.append(
            ft.Text(msg, color=color, size=13, font_family="monospace")
        )
        safe_update()

    ocr_setup_running = threading.Event()

    def prepare_ocr(_e=None):
        if not ocr_checkbox.value or ocr_setup_running.is_set():
            return
        ocr_setup_running.set()
        ocr_checkbox.disabled = True
        log(t("log_ocr_prepare"), CYAN)

        def run_setup():
            try:
                ensure_ocr_environment(progress=lambda message: log(message, FG_DIM))
            except Exception as ex:
                log(t("log_ocr_failed", error=ex), RED)
            finally:
                ocr_setup_running.clear()
                ocr_checkbox.disabled = False
                safe_update()

        threading.Thread(target=run_setup, daemon=True).start()

    ocr_checkbox.on_change = prepare_ocr

    def make_tag(path: Path) -> ft.Container:
        def remove(e, p=path):
            selected_files.remove(p)
            refresh_file_list()

        return ft.Container(
            content=ft.Row(
                [
                    ft.Text(path.name, size=12, color="#ffffff", no_wrap=True),
                    ft.IconButton(
                        icon=ft.Icons.CLOSE,
                        icon_size=12,
                        icon_color=FG_DIM,
                        style=ft.ButtonStyle(padding=ft.Padding(0, 0, 0, 0)),
                        on_click=remove,
                    ),
                ],
                spacing=2,
                tight=True,
            ),
            bgcolor=BG_DARK,
            border=border_style,
            border_radius=20,
            padding=ft.Padding(left=10, right=4, top=4, bottom=4),
        )

    def refresh_file_list():
        tags_row.controls.clear()
        for f in selected_files:
            tags_row.controls.append(make_tag(f))
        files_tags_container.visible = bool(selected_files)
        has_audio = any(f.suffix.lower() in AUDIO_EXTENSIONS for f in selected_files)
        has_media_link = any(
            is_media_site(ln) or is_youtube_url(ln) for ln in parse_link_list(links_field.value or "")
        )
        audio_settings_row.visible = has_audio or has_media_link
        update_eta()

    def pick_files(e):
        paths = open_file_dialog()
        for p in paths:
            if p not in selected_files:
                selected_files.append(p)
        refresh_file_list()

    def clear_files(e):
        selected_files.clear()
        refresh_file_list()

    # Whisper sebességbecslés (beam_size=1, RTX 30xx mért adatok alapján)
    # large CUDA: mért 242 fr/s ≈ 2.4× realtime RTX 3080-on
    # turbo = large-v3-turbo: ~8× gyorsabb mint large, hasonló minőség
    WHISPER_SPEED = {
        "tiny":   {"cuda": 30,  "cpu": 3},
        "base":   {"cuda": 15,  "cpu": 1.5},
        "small":  {"cuda": 8,   "cpu": 0.7},
        "medium": {"cuda": 4,   "cpu": 0.3},
        "turbo":  {"cuda": 10,  "cpu": 0.8},
        "large":  {"cuda": 2.4, "cpu": 0.15},
    }

    def get_audio_info(path: Path, model: str) -> tuple[float | None, float | None]:
        """Returns (audio_duration_s, estimated_processing_s) – ffprobe-val, gyors."""
        try:
            r = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                capture_output=True, text=True, timeout=5,
            )
            duration = float(r.stdout.strip())
            device = "cuda" if _cuda else "cpu"
            speed = WHISPER_SPEED.get(model, {}).get(device, 5)
            return duration, duration / speed
        except Exception:
            return None, None

    def fmt_seconds(s: float) -> str:
        if s < 60:
            return t("dur_sec", n=int(s) + 1)
        if s < 3600:
            return t("dur_min", n=int(s / 60) + 1)
        h, m = divmod(int(s) // 60, 60)
        return t("dur_hm", h=h, m=m)

    def fmt_duration(s: float) -> str:
        m, sec = divmod(int(s), 60)
        return f"{m}:{sec:02d}"

    def fmt_hms(s: float) -> str:
        """Videóhossz emberi formában: 1:23:45 vagy 23:45."""
        h, rem = divmod(int(s), 3600)
        m, sec = divmod(rem, 60)
        return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"

    def update_eta(_e=None):
        audio_files = [f for f in selected_files if f.suffix.lower() in AUDIO_EXTENSIONS]
        if not audio_files:
            eta_container.visible = False
            page.update()
            return

        model = model_dd.value or "turbo"
        controls = []
        total_eta = 0.0
        for f in audio_files:
            dur_s, eta_s = get_audio_info(f, model)
            if dur_s and eta_s:
                controls.append(ft.Text(
                    f"  {f.name}   {fmt_duration(dur_s)}  →  {fmt_seconds(eta_s)}",
                    size=12, color=YELLOW, font_family="monospace",
                ))
                total_eta += eta_s
            else:
                controls.append(ft.Text(
                    f"  {f.name}   {t('eta_unknown')}",
                    size=12, color=FG_DIM, font_family="monospace",
                ))
        if len(audio_files) > 1 and total_eta:
            controls.append(ft.Text(
                "  " + t("eta_total", eta=fmt_seconds(total_eta)),
                size=12, color=YELLOW, weight=ft.FontWeight.W_600, font_family="monospace",
            ))
        eta_column.controls = controls
        eta_container.visible = True
        page.update()

    model_dd.on_change = update_eta  # type: ignore[attr-defined]

    audio_settings_row.controls.append(ft.IconButton(
        icon=ft.Icons.REFRESH,
        icon_size=16,
        icon_color=FG_DIM,
        tooltip=t("eta_recalc"),
        on_click=update_eta,
    ))

    def notify_done(errors: int):
        """Hangjelzés + villogó tálca-ikon a futás végén."""
        try:
            import ctypes
            import winsound

            beep = winsound.MB_ICONHAND if errors else winsound.MB_ICONASTERISK
            winsound.MessageBeep(beep)
            hwnd = ctypes.windll.user32.FindWindowW(None, page.title)
            if hwnd:
                ctypes.windll.user32.FlashWindow(hwnd, True)
        except Exception:
            pass

    def note_outdated(ex: Exception):
        if flag_update_if_outdated(ex):
            log(t("log_outdated"), YELLOW)

    def run_whisper_batch(items: list[dict], lang, model):
        """A kijelölt (felirat nélküli) videók hangját letölti és Whisperrel átírja."""
        spinner.visible = True
        safe_update()
        ok = 0
        errs = 0
        n = len(items)
        for i, cand in enumerate(items, 1):
            title = cand["title"] if len(cand["title"]) <= 55 else cand["title"][:54] + "…"
            live = ft.Text(
                f"⬇  [{i}/{n}]  {title}  — {t('wb_downloading')}",
                size=13, color=FG_DIM, font_family="monospace",
            )
            status_log.controls.append(live)
            safe_update()
            tmpdir = tempfile.mkdtemp(prefix="mtd_")
            try:
                audio_path = download_media_audio(cand["url"], tmpdir)

                _wp_last = [0.0]

                def _on_progress(msg, ctrl=live, idx=i, _t=_wp_last):
                    ctrl.value = f"   [{idx}/{n}]  {msg}"
                    now = time.monotonic()
                    if now - _t[0] >= 0.15:
                        _t[0] = now
                        try:
                            ctrl.update()
                        except Exception:
                            pass

                result = md.convert(
                    str(audio_path),
                    whisper_language=lang,
                    whisper_model=model,
                    whisper_progress_fn=_on_progress,
                )
                out_text = result.text_content
                # ha van metaadat, a felirat-alapú kimenettel egyező fejlécet kap
                header = youtube_metadata_markdown(cand)
                if header:
                    out_text = f"{header}\n### Transcript\n{whisper_transcript_body(out_text)}\n"
                out_path = cand["out_path"]
                out_path.write_text(out_text, encoding="utf-8")
                record_link_result(out_path.parent, cand["url"])
                status_log.controls.remove(live)
                log(f"✓  [{i}/{n}]  {title}  →  {out_path.name} {t('method_whisper')}", GREEN)
                ok += 1
            except Exception as ex:
                try:
                    status_log.controls.remove(live)
                except ValueError:
                    pass
                record_link_result(cand["out_path"].parent, cand["url"], f"Whisper: {ex}")
                log(f"✗  [{i}/{n}]  {title}: {ex}", RED)
                note_outdated(ex)
                errs += 1
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

        spinner.visible = False
        refresh_retry_button()
        log("\n" + t("wb_done", ok=ok, errors=errs), RED if errs else CYAN)
        notify_done(errs)

    def offer_whisper_retry(candidates: list[dict], lang, model):
        """Batch végi ablak: a felirat nélkül maradt videók Whisper-átírásának felajánlása."""
        device = "cuda" if _cuda else "cpu"
        speed = WHISPER_SPEED.get(model, {}).get(device, 5)

        checkboxes: list[ft.Checkbox] = []
        has_long = False
        for cand in candidates:
            dur = cand.get("duration")
            title = cand["title"] if len(cand["title"]) <= 48 else cand["title"][:47] + "…"
            if dur:
                eta = fmt_seconds(dur / speed)
                label = f"{title}   ·   {fmt_hms(dur)}   ·   {t('wd_eta', eta=eta)}"
                preselect = dur < 3600  # 1 óránál hosszabbat csak kérésre
                has_long = has_long or dur >= 3600
            else:
                label = f"{title}   ·   {t('wd_unknown')}"
                preselect = False
            checkboxes.append(ft.Checkbox(
                label=label,
                value=preselect,
                data=cand,
                active_color=GREEN,
                check_color=BG_DARK,
                label_style=ft.TextStyle(color=FG, size=12),
            ))

        def _close():
            # A Flet saját dialógus-vermet kezel; kézi overlay-manipulációval
            # a bezárás nem jut el a klienshez, és a modális ablak beragad.
            page.pop_dialog()
            safe_update()

        def _cancel(e):
            _close()
            log(t("wd_skipped"), FG_DIM)

        def _start(e):
            selected = [cb.data for cb in checkboxes if cb.value]
            _close()
            if not selected:
                log(t("wd_none_selected"), YELLOW)
                return
            threading.Thread(
                target=run_whisper_batch, args=(selected, lang, model), daemon=True
            ).start()

        content_items: list[ft.Control] = [
            ft.Text(tn("wd_intro", len(candidates)), color=FG_DIM, size=12),
            *checkboxes,
        ]
        if has_long:
            content_items.append(ft.Text(
                t("wd_long"),
                color=YELLOW, size=11, italic=True,
            ))

        dlg = ft.AlertDialog(
            modal=True,
            bgcolor=BG_DARK,
            title=ft.Text(t("wd_title"), color=FG, weight=ft.FontWeight.BOLD),
            content=ft.Column(
                content_items,
                tight=True,
                spacing=8,
                width=540,
                height=min(120 + 44 * len(checkboxes), 420),
                scroll=ft.ScrollMode.AUTO,
            ),
            actions=[
                ft.TextButton(t("wd_cancel"), style=ft.ButtonStyle(color=FG_DIM), on_click=_cancel),
                ft.TextButton(t("wd_start"), style=ft.ButtonStyle(color=GREEN), on_click=_start),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        page.show_dialog(dlg)
        safe_update()

    def convert(e):
        if spinner.visible:
            return
        status_log.controls.clear()
        ocr_progress_panel.visible = False
        spinner.visible = True
        copy_label.value = ""
        page.update()

        lang = language_dd.value if language_dd.value != "auto" else None
        model = model_dd.value or "turbo"

        def run():
            try:
                run_batch()
            except Exception as ex:
                # pl. nem írható kimeneti mappa: a hiba látszódjon, és a Konvertálás gomb
                # ne ragadjon be (a spinner.visible tiltja az újabb indítást)
                log(t("log_unexpected_error", error=ex), RED)
                spinner.visible = False
                safe_update()

        def run_batch():
            converted = 0
            errors = 0
            use_ocr = bool(ocr_checkbox.value)
            out_dir = current_output[0]
            out_dir.mkdir(parents=True, exist_ok=True)

            if use_ocr:
                log(t("log_ocr_prepare"), CYAN)
                try:
                    # Also covers restored selections and Convert clicked during setup.
                    # The setup lock waits for any checkbox-triggered installation.
                    ensure_ocr_environment(progress=lambda message: log(message, FG_DIM))
                except Exception as ex:
                    log(t("log_ocr_failed", error=ex), RED)
                    spinner.visible = False
                    safe_update()
                    return

            skipped = 0
            # felirat nélkül maradt videók – a batch végén Whisper-átírást ajánlunk fel rájuk
            whisper_candidates: list[dict] = []
            # az első IP-tiltás után a további YouTube-linkeket már le sem kérjük (elhalasztjuk)
            youtube_blocked = False
            deferred = 0
            _yt_last: list[float | None] = [None]

            def youtube_pause(url: str, progress_fn) -> None:
                """Két YouTube-lekérés között kivárja a YOUTUBE_PAUSE_S szünetet."""
                if not is_youtube_url(url) or _yt_last[0] is None:
                    return
                wait = YOUTUBE_PAUSE_S - (time.monotonic() - _yt_last[0])
                if wait > 0:
                    progress_fn(t("log_yt_pause", n=int(wait) + 1))
                    time.sleep(wait)

            def youtube_done(url: str) -> None:
                if is_youtube_url(url):
                    _yt_last[0] = time.monotonic()

            def note_youtube_block(ex: Exception) -> bool:
                """True, ha ez az első tiltás a futásban (ilyenkor egyszer figyelmeztetünk)."""
                if not (isinstance(ex, TranscriptMissingError) and ex.blocked) or youtube_blocked:
                    return False
                log(t("log_yt_blocked"), YELLOW)
                return True

            for path in selected_files:
                out_path = out_dir / (path.stem + ".md")
                resolved_path = choose_output_path(out_path)
                if resolved_path is None:
                    log(f"⏭  {path.name}  {t('log_skipped_exists')}", FG_DIM)
                    skipped += 1
                    continue
                out_path = resolved_path

                is_audio = path.suffix.lower() in AUDIO_EXTENSIONS
                t0 = None
                live_ctrl = None
                progress_fn = None
                try:
                    if is_audio:
                        dur_s, eta_s = get_audio_info(path, model)
                        device_str = f"CUDA • {_device_name}" if _cuda else "CPU"
                        dur_str = f"  {fmt_duration(dur_s)} audio" if dur_s else ""
                        eta_str = f"  {t('log_audio_eta', eta=fmt_seconds(eta_s))}" if eta_s else ""
                        log(f"⏳  {path.name}  [{device_str} • {model}{dur_str}{eta_str}]", FG_DIM)

                        t0 = time.monotonic()
                        live_ctrl = ft.Text(f"   ⟳  {t('log_starting')}", size=13, color=FG_DIM, font_family="monospace")
                        status_log.controls.append(live_ctrl)
                        safe_update()

                        _prog_last = [0.0]

                        def _on_progress(msg, ctrl=live_ctrl, _t=_prog_last):
                            ctrl.value = msg
                            now = time.monotonic()
                            if now - _t[0] >= 0.15:
                                _t[0] = now
                                try:
                                    ctrl.update()
                                except Exception:
                                    pass

                        progress_fn = _on_progress

                    if use_ocr and path.suffix.lower() in OCR_EXTENSIONS:
                        t0 = time.monotonic()
                        ocr_progress_title.value = path.name
                        ocr_progress_panel.visible = True
                        ocr_progress_bar.color = CYAN
                        last_update = [0.0]

                        def update_ocr_status(info):
                            ocr_progress_label.value = t("ocr_progress_elapsed", message=info.message,
                                                        time=fmt_hms(info.elapsed))
                            ocr_progress_bar.value = info.fraction
                            now = time.monotonic()
                            if now - last_update[0] >= 0.15 or info.fraction == 1:
                                last_update[0] = now
                                safe_update()

                        markdown, image_count = convert_file_with_ocr(
                            path, progress=lambda message: log(message, FG_DIM), status=update_ocr_status,
                        )
                        if image_count:
                            log(tn("log_ocr_pages" if path.suffix.lower() == ".pdf" else "log_ocr_images", image_count), CYAN)
                        else:
                            log(t("log_pdf_text_ok" if path.suffix.lower() == ".pdf" else "log_ocr_none"), FG_DIM)
                    else:
                        result = md.convert(
                            str(path),
                            whisper_language=lang,
                            whisper_model=model,
                            whisper_progress_fn=progress_fn,
                        )
                        markdown = result.text_content
                    out_path.write_text(markdown, encoding="utf-8")
                    if use_ocr and path.suffix.lower() in OCR_EXTENSIONS:
                        ocr_progress_bar.value = 1
                        ocr_progress_bar.color = GREEN
                        ocr_progress_label.value = t("ocr_progress_elapsed", message=t("ocr_progress_done"),
                                                    time=fmt_hms(time.monotonic() - t0))
                        safe_update()

                    if live_ctrl is not None:
                        status_log.controls.remove(live_ctrl)

                    elapsed_str = f"  [{fmt_seconds(time.monotonic() - t0)}]" if t0 is not None else ""
                    log(f"✓  {path.name}  →  {out_path.name}{elapsed_str}", GREEN)
                    converted += 1
                except Exception as ex:
                    if use_ocr and path.suffix.lower() in OCR_EXTENSIONS:
                        ocr_progress_bar.value = 0
                        ocr_progress_bar.color = RED
                        ocr_progress_label.value = t("ocr_progress_failed")
                    if live_ctrl is not None:
                        try:
                            status_log.controls.remove(live_ctrl)
                        except ValueError:
                            pass
                    log(f"✗  {path.name}: {ex}", RED)
                    errors += 1

            # ugyanaz a videó többször a listában (pl. &t= vagy &list= eltéréssel) → csak egyszer
            all_links = parse_link_list(links_field.value or "")
            link_list: list[str] = []
            seen: set[str] = set()
            for ln in all_links:
                if url_to_basename(ln) not in seen:
                    seen.add(url_to_basename(ln))
                    link_list.append(ln)
            duplicates = len(all_links) - len(link_list)
            if duplicates:
                log(tn("log_duplicates", duplicates), FG_DIM)
                skipped += duplicates
            n_links = len(link_list)
            # futásonként egyszer kérdezünk, hogy hosszú lista folytatásakor ne linkenként kelljen
            done_count = sum(existing_output(out_dir, ln) is not None for ln in link_list)
            overwrite_done = done_count > 0 and confirm_overwrite_links(done_count)

            for i, url in enumerate(link_list, 1):
                short = url if len(url) <= 55 else url[:54] + "…"
                basename = url_to_basename(url)

                out_path = existing_output(out_dir, url)
                if out_path is not None and not overwrite_done:
                    record_link_result(out_dir, url)
                    log(f"⏭  [{i}/{n_links}]  {short}  {t('log_already_done')}", FG_DIM)
                    skipped += 1
                    continue

                if out_path is None:
                    resolved_path = choose_output_path(out_dir / f"{basename}.md")
                    if resolved_path is None:
                        log(f"⏭  [{i}/{n_links}]  {short}  {t('log_skipped_exists')}", FG_DIM)
                        skipped += 1
                        continue
                    out_path = resolved_path

                if youtube_blocked and is_youtube_url(url):
                    # metaadat-lekérés nélkül (az is YouTube-kérés lenne): cím helyett az URL látszik
                    whisper_candidates.append({"url": url, "title": url, "duration": None, "out_path": out_path})
                    record_link_result(out_dir, url, t("reason_deferred"))
                    log(f"⏸  [{i}/{n_links}]  {short}  {t('log_deferred')}", YELLOW)
                    deferred += 1
                    continue

                live = ft.Text(f"⏳  [{i}/{n_links}]  {short}", size=13, color=FG_DIM, font_family="monospace")
                status_log.controls.append(live)
                safe_update()

                method = ""
                _lp_last = [0.0]

                def _on_link_progress(msg, ctrl=live, idx=i, _t=_lp_last):
                    ctrl.value = f"   [{idx}/{n_links}]  {msg}"
                    now = time.monotonic()
                    if now - _t[0] >= 0.15:
                        _t[0] = now
                        try:
                            ctrl.update()
                        except Exception:
                            pass

                try:
                    youtube_pause(url, _on_link_progress)
                    out_text, method = convert_link(md, url, lang, model, _on_link_progress)
                    out_path.write_text(out_text, encoding="utf-8")
                    record_link_result(out_dir, url)
                    status_log.controls.remove(live)
                    log(f"✓  [{i}/{n_links}]  {short}  →  {out_path.name}{method}", GREEN)
                    converted += 1
                except Exception as ex:
                    try:
                        status_log.controls.remove(live)
                    except ValueError:
                        pass
                    if isinstance(ex, TranscriptMissingError) and ex.candidate:
                        whisper_candidates.append({**ex.candidate, "out_path": out_path})
                    record_link_result(out_dir, url, str(ex))
                    log(f"✗  [{i}/{n_links}]  {short}: {ex}", RED)
                    note_outdated(ex)
                    errors += 1
                    youtube_blocked = note_youtube_block(ex) or youtube_blocked
                finally:
                    youtube_done(url)
            spinner.visible = False
            refresh_retry_button()
            if converted == 0 and errors == 0 and skipped == 0 and deferred == 0:
                log(t("log_nothing_selected"), YELLOW)
            else:
                skip_str = t("log_summary_skipped", n=skipped) if skipped else ""
                defer_str = t("log_summary_deferred", n=deferred) if deferred else ""
                summary_color = RED if errors else YELLOW if deferred else CYAN
                log(
                    "\n" + t("log_summary", ok=converted, errors=errors, deferred=defer_str,
                             skipped=skip_str, folder=out_dir),
                    summary_color,
                )
                if errors:
                    log(tn("log_errors_warning", errors), RED)
                if errors or deferred:
                    failed_count = len(read_failed_links(out_dir))
                    if failed_count:
                        log(tn("log_failed_saved", failed_count, path=out_dir / FAILED_LINKS_NAME), YELLOW)
                notify_done(errors + deferred)
                if whisper_candidates:
                    offer_whisper_retry(whisper_candidates, lang, model)

        threading.Thread(target=run, daemon=True).start()

    def format_row(icon, label: str, exts: str) -> ft.Row:
        return ft.Row([
            ft.Container(
                content=ft.Icon(icon, size=18, color=CYAN),
                width=32, height=32, alignment=ft.Alignment.CENTER,
                bgcolor=ft.Colors.with_opacity(0.08, CYAN), border_radius=9,
            ),
            ft.Column([
                ft.Text(label, size=12, weight=ft.FontWeight.W_600, color=FG),
                ft.Text(exts, size=11, color=FG_DIM),
            ], spacing=0, tight=True),
        ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    formats = [
        (ft.Icons.DESCRIPTION_OUTLINED, t("fmt_documents"), "PDF, DOCX, DOC, PPTX"),
        (ft.Icons.TABLE_CHART_OUTLINED, t("fmt_spreadsheets"), "XLSX, XLS, CSV"),
        (ft.Icons.ARTICLE_OUTLINED, t("fmt_web"), "HTML, HTM, XML, RSS"),
        (ft.Icons.MENU_BOOK_OUTLINED, t("fmt_ebooks"), "EPUB, AZW3, MOBI, FB2"),
        (ft.Icons.DATA_OBJECT, t("fmt_notebooks"), "IPYNB, JSON"),
        (ft.Icons.IMAGE_OUTLINED, t("fmt_images"), "PNG, JPG, JPEG, GIF, BMP, WEBP"),
        (ft.Icons.AUDIO_FILE_OUTLINED, t("fmt_audio"), "MP3, WAV, M4A, MP4"),
        (ft.Icons.MAIL_OUTLINE, t("fmt_outlook"), "MSG"),
        (ft.Icons.FOLDER_ZIP_OUTLINED, t("fmt_archives"), "ZIP"),
    ]
    half = (len(formats) + 1) // 2
    BUBBLE_W = 540
    formats_bubble = ft.Container(
        content=ft.Column([
            ft.Row([
                ft.Icon(ft.Icons.AUTO_AWESOME, size=16, color=CYAN),
                ft.Text(t("formats_title"), size=14, weight=ft.FontWeight.BOLD, color=FG),
            ], spacing=8),
            ft.Divider(height=1, color=BORDER),
            ft.Row([
                ft.Column([format_row(*f) for f in formats[:half]], spacing=12, tight=True, width=240),
                ft.Column([format_row(*f) for f in formats[half:]], spacing=12, tight=True, width=240),
            ], spacing=16, vertical_alignment=ft.CrossAxisAlignment.START),
        ], spacing=12, tight=True),
        width=BUBBLE_W,
        padding=ft.Padding(left=18, right=18, top=14, bottom=16),
        bgcolor=BG_DARK,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, CYAN)),
        border_radius=16,
        shadow=ft.BoxShadow(blur_radius=24, spread_radius=1, color=ft.Colors.with_opacity(0.5, "#000000"),
                            offset=ft.Offset(0, 8)),
        visible=False,
    )
    page.overlay.append(formats_bubble)

    info_tile = ft.Container(
        content=ft.Icon(ft.Icons.INFO_OUTLINE, size=24, color=CYAN),
        width=42, height=42, alignment=ft.Alignment.CENTER, border_radius=21,
        bgcolor=ft.Colors.with_opacity(0.10, CYAN),
        border=ft.Border.all(1.5, ft.Colors.with_opacity(0.45, CYAN)),
        animate=ft.Animation(150, ft.AnimationCurve.EASE_OUT),
    )

    def show_formats(e):
        # A csempe bal felső sarka ablak-koordinátában; a buborék alatta nyílik, ablakon belül tartva.
        x = e.global_position.x - e.local_position.x
        y = e.global_position.y - e.local_position.y
        max_left = (page.width or page.window.width or 770) - BUBBLE_W - 12
        formats_bubble.left = max(12, min(x, max_left))
        formats_bubble.top = y + 42 + 8
        formats_bubble.visible = True
        info_tile.bgcolor = ft.Colors.with_opacity(0.20, CYAN)
        page.update()

    def hide_formats(_e):
        formats_bubble.visible = False
        info_tile.bgcolor = ft.Colors.with_opacity(0.10, CYAN)
        page.update()

    info_button = ft.GestureDetector(
        content=info_tile,
        on_enter=show_formats,
        on_exit=hide_formats,
        mouse_cursor=ft.MouseCursor.HELP,
    )

    def platform_tile(name: str, slug: str, color: str, tooltip: str) -> ft.Container:
        logo = ft.Image(
            src=f"brands/{slug}.svg", width=21, height=21,
            fit=ft.BoxFit.CONTAIN, semantics_label=name,
        )

        def on_hover(e):
            hovered = e.data is True
            e.control.bgcolor = ft.Colors.with_opacity(0.16 if hovered else 0.07, color)
            e.control.border = ft.Border.all(1, ft.Colors.with_opacity(0.55 if hovered else 0.2, color))
            e.control.update()

        return ft.Container(
            content=logo, width=38, height=38, alignment=ft.Alignment.CENTER,
            border_radius=11, bgcolor=ft.Colors.with_opacity(0.07, color),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.2, color)),
            tooltip=tooltip, on_hover=on_hover, animate=ft.Animation(150, ft.AnimationCurve.EASE_OUT),
        )

    platforms_row = ft.Row([
        ft.Column([
            ft.Text(t("header_title"), size=13, weight=ft.FontWeight.W_600, color=FG),
            ft.Text(t("header_subtitle"), size=11, color=FG_DIM),
        ], spacing=0, tight=True),
        ft.Container(width=1, height=28, bgcolor=BORDER, margin=ft.Margin(left=6, right=6, top=0, bottom=0)),
        info_button,
        platform_tile("TikTok", "tiktok", "#F4EEE8", t("tip_tiktok")),
        platform_tile("YouTube", "youtube", "#FF5D5D", t("tip_youtube")),
        platform_tile("Facebook", "facebook", "#5B9BFF", t("tip_facebook")),
        platform_tile("Instagram", "instagram", "#F58AB4", t("tip_instagram")),
        platform_tile("X / Twitter", "x", "#F4EEE8", t("tip_x")),
    ], spacing=8, height=48, scroll=ft.ScrollMode.AUTO, expand=True,
       vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def switch_language(code: str):
        if code == get_language():
            return
        if spinner.visible or ocr_setup_running.is_set():
            log(t("lang_switch_busy"), YELLOW)
            return
        set_language(code)
        save_settings(ui_language=code)
        state = {
            "md": md,
            "files": list(selected_files),
            "links": links_field.value or "",
            "ocr": bool(ocr_checkbox.value),
            "audio_lang": language_dd.value,
            "model": model_dd.value,
            "log": [(c.value, c.color) for c in status_log.controls if isinstance(c, ft.Text)],
        }
        page.overlay.clear()
        page.controls.clear()
        main(page, state)

    def lang_segment(code: str) -> ft.Control:
        active = code == get_language()
        segment = ft.Container(
            content=ft.Text(code.upper(), size=12, weight=ft.FontWeight.W_700,
                            color=BG_DARK if active else FG_DIM),
            width=34, height=26, alignment=ft.Alignment.CENTER, border_radius=7,
            bgcolor=CYAN if active else None,
        )
        if active:
            return segment
        return ft.GestureDetector(content=segment, mouse_cursor=ft.MouseCursor.CLICK,
                                  on_tap=lambda _e: switch_language(code))

    # Felület nyelve: két szegmensű kapcsoló a fejléc jobb szélén, a mezők sötét hátterével
    lang_switch = ft.Container(
        content=ft.Row([
            ft.Icon(ft.Icons.TRANSLATE, size=16, color=FG_DIM),
            ft.Row([lang_segment(c) for c in LANGUAGES], spacing=2, tight=True),
        ], spacing=8, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        padding=ft.Padding(left=10, right=4, top=4, bottom=4),
        bgcolor=BG_DARK,
        border=border_style,
        border_radius=10,
        tooltip=t("lang_switch_tip"),
    )

    header_row = ft.Row([platforms_row, lang_switch], spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER)

    copy_label = ft.Text("", size=12, color=GREEN)

    output_path_label = ft.Text(
        str(current_output[0]),
        size=14,
        color=FG_DIM,
        expand=True,
        no_wrap=True,
        overflow=ft.TextOverflow.ELLIPSIS,
    )

    def browse_output(e):
        folder = open_folder_dialog()
        if folder:
            folder.mkdir(parents=True, exist_ok=True)
            current_output[0] = folder
            save_settings(output_dir=str(folder))
            output_path_label.value = str(folder)
            refresh_retry_button()
            update_link_count()

    spinner = ft.ProgressRing(
        width=20, height=20,
        stroke_width=2,
        color=FG,
        visible=False,
    )

    def copy_log():
        lines = [c.value for c in status_log.controls if isinstance(c, ft.Text)]  # type: ignore[union-attr]
        text = "\n".join(lines)
        subprocess.Popen(["clip"], stdin=subprocess.PIPE).communicate(
            input=("﻿" + text).encode("utf-16-le")
        )
        copy_label.value = t("copied")
        page.update()

    # ── Elrendezés: fejléc → Források → Beállítások → Konvertálás → napló ──────
    sources_card = card(
        section_label(t("sec_files")),
        ft.Row([
            mk_btn(t("btn_pick_files"), ft.Icons.UPLOAD_FILE, pick_files),
            mk_btn(t("btn_clear_files"), ft.Icons.DELETE_OUTLINE, clear_files),
        ], spacing=12),
        files_tags_container,
        ft.Divider(height=1, color=BORDER),
        ft.Row([
            section_label(t("sec_links")),
            ft.Container(expand=True),
            link_count_label,
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ft.Row([
            mk_btn(t("btn_load_links"), ft.Icons.PLAYLIST_ADD, load_links),
            mk_btn(t("btn_clear_links"), ft.Icons.CLEAR_ALL, clear_links),
            retry_btn,
        ], spacing=12),
        ft.Row([links_field]),
    )

    output_row = ft.Container(
        content=ft.Row([
            ft.Icon(ft.Icons.FOLDER_OPEN, size=18, color=FG_DIM),
            output_path_label,
            mk_btn(t("btn_output_folder"), ft.Icons.DRIVE_FOLDER_UPLOAD, browse_output),
        ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=BG_DARK,
        border=border_style,
        border_radius=10,
        padding=ft.Padding(left=16, right=4, top=4, bottom=4),
    )

    settings_card = card(
        section_label(t("sec_output")),
        output_row,
        ocr_checkbox,
        ocr_progress_panel,
        audio_settings_row,
        eta_container,
    )

    convert_row = ft.Row([
        ft.Container(expand=True),
        spinner,
        mk_btn(t("btn_convert"), ft.Icons.PLAY_ARROW, convert, style=convert_btn_style, height=48),
    ], spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    console_box = ft.Container(
        content=ft.Column([
            ft.Container(
                content=ft.Row([
                    section_label(t("sec_log")),
                    ft.Row([
                        copy_label,
                        ft.IconButton(
                            icon=ft.Icons.CONTENT_COPY,
                            icon_size=16,
                            icon_color=FG_DIM,
                            tooltip=t("copy_tip"),
                            style=ft.ButtonStyle(padding=ft.Padding(6, 6, 6, 6)),
                            on_click=lambda e: copy_log(),
                        ),
                    ], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.Padding(left=16, right=8, top=4, bottom=4),
                border=ft.Border(bottom=ft.BorderSide(1, BORDER)),
            ),
            ft.Container(content=status_log, padding=16, expand=True),
        ], spacing=0, expand=True),
        bgcolor=BG_DARK,
        border=border_style,
        border_radius=14,
        expand=True,
    )

    if restore:
        selected_files.extend(restore["files"])
        links_field.value = restore["links"]
        ocr_checkbox.value = restore["ocr"]
        language_dd.value = restore["audio_lang"]
        if any(o.key == restore["model"] for o in model_dd.options):
            model_dd.value = restore["model"]
        for value, color in restore["log"]:
            log(value, color or FG)

    page.add(
        header_row,
        sources_card,
        settings_card,
        convert_row,
        console_box,
    )
    if restore:
        refresh_file_list()
        update_link_count()
        if ocr_checkbox.value:
            prepare_ocr()


if __name__ == "__main__":
    ft.run(main, assets_dir=str(ASSETS_DIR))
