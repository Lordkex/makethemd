#!/bin/sh
# MakeThemd launcher for Linux.
#
# First start (no working .venv yet): checks the requirements and installs what is missing.
# - Python 3.12 with venv and Tkinter (the single project version, see makethemd/paths.py):
#   if none is found, uv installs it into this project's .local/uv folder (no sudo needed;
#   uv itself goes there too if missing).
# - System packages (GTK and libsecret for the window, ffmpeg, Node.js): installed with apt
#   after asking, since that needs sudo. On other distributions they are listed instead.
# Later starts skip these checks. A .venv made with another Python version is recreated.

CDPATH= cd -- "$(dirname -- "$0")" || exit 1
venv_python="$PWD/.venv/bin/python"
setup_python="$venv_python"
# uv and the Python it installs stay inside the project (.local is in .gitignore)
uv_home="$PWD/.local/uv"
export UV_PYTHON_INSTALL_DIR="$uv_home/python"
export UV_CACHE_DIR="$uv_home/cache"
PATH="$uv_home/bin:$PATH"

say() {
    printf '%s\n' "$*"
}

warn() {
    printf '%s\n' "$*" >&2
}

has() {
    command -v "$1" >/dev/null 2>&1
}

# Yes/no question. Without a terminal (e.g. started from a desktop icon) the answer is $2.
ask() {
    if [ -t 0 ]; then
        printf '%s [Y/n] ' "$1"
        read -r answer || answer=n
        case $answer in
            [nN]*) return 1 ;;
            *) return 0 ;;
        esac
    fi
    [ "$2" = y ]
}

has_library() {
    { ldconfig -p 2>/dev/null || /sbin/ldconfig -p 2>/dev/null; } | grep -q "$1"
}

python_supported() {
    "$1" -c 'import sys, tkinter; sys.exit(sys.version_info[:2] != (3, 12))' \
        >/dev/null 2>&1
}

python_usable() {
    python_supported "$1" && "$1" -c 'import ensurepip, venv' >/dev/null 2>&1
}

find_python() {
    for candidate in python3.12 python3; do
        if python_usable "$candidate"; then
            command -v "$candidate"
            return 0
        fi
    done
    if has uv; then
        candidate=$(uv python find 3.12 2>/dev/null) && python_usable "$candidate" &&
            printf '%s\n' "$candidate"
        return
    fi
    return 1
}

install_uv() {
    has uv && return 0
    say 'Installing uv (Python installer) into .local/uv...'
    # unmanaged: installs only into this folder, no ~/.profile edit and no receipt in ~/.config
    if has curl; then
        curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$uv_home/bin" sh
    elif has wget; then
        wget -qO- https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$uv_home/bin" sh
    fi
    has uv
}

install_python() {
    say 'No Python 3.12 with venv and Tkinter was found.'
    ask 'Install Python 3.12 into the project folder (.local/uv) with uv (no sudo needed)?' y || return 1
    install_uv || {
        warn 'Could not install uv. Install curl or wget, or install uv yourself: https://docs.astral.sh/uv/'
        return 1
    }
    uv python install --no-bin 3.12
}

# The first apt package name that exists, for names that differ between releases
apt_package() {
    for name in "$@"; do
        if apt-cache show "$name" >/dev/null 2>&1; then
            printf '%s' "$name"
            return 0
        fi
    done
    printf '%s' "$1"
}

check_system_packages() {
    missing=
    packages=
    if ! has_library 'libgtk-3\.so\.0'; then
        missing="$missing GTK3"
        packages="$packages $(apt_package libgtk-3-0t64 libgtk-3-0)"
    fi
    if ! has_library 'libsecret-1\.so\.0'; then
        missing="$missing libsecret"
        packages="$packages libsecret-1-0"
    fi
    if ! has ffmpeg; then
        missing="$missing ffmpeg"
        packages="$packages ffmpeg"
    fi
    if ! has node && ! has deno; then
        missing="$missing Node.js"
        packages="$packages nodejs"
    fi
    [ -z "$missing" ] && return 0

    say "Missing system packages:$missing"
    if ! has apt-get; then
        warn "Install them with your package manager (see the README), then start again."
        return 0
    fi
    if ask "Install them now with sudo apt-get install$packages?" n; then
        # shellcheck disable=SC2086  # word splitting of the package list is intended
        sudo apt-get install -y $packages ||
            { sudo apt-get update && sudo apt-get install -y $packages; } ||
            warn 'The installation failed. The app starts anyway, but some features may not work.'
    else
        warn "Skipped. Install later with: sudo apt-get install$packages"
    fi
}

check_optional_tools() {
    has ebook-convert || say 'Optional: calibre for AZW3/MOBI/FB2/DjVu (sudo apt-get install calibre).'
    has exiftool || say 'Optional: exiftool for image metadata (sudo apt-get install libimage-exiftool-perl).'
}

if ! "$venv_python" -c '' >/dev/null 2>&1; then
    say 'First start: checking the requirements...'
    check_system_packages
    check_optional_tools
    setup_python=
elif ! python_supported "$venv_python"; then
    say 'The project .venv uses another Python version; it will be recreated with Python 3.12.'
    setup_python=
fi

if [ -z "$setup_python" ]; then
    if ! setup_python=$(find_python); then
        install_python && setup_python=$(find_python) || {
            warn 'Install Python 3.12 with venv and Tkinter. See the README.'
            exit 1
        }
    fi
    say "Using $setup_python"
fi

say 'Starting MakeThemd...'

if ! "$setup_python" -m makethemd.setup_env; then
    warn 'Could not set up the project environment. See the message above.'
    exit 1
fi

if ! "$venv_python" -m makethemd.updater; then
    warn 'Downloader update failed. Starting with the installed packages.'
fi

exec "$venv_python" -m makethemd
