#!/bin/sh

CDPATH= cd -- "$(dirname -- "$0")" || exit 1
venv_python="$PWD/.venv/bin/python"
setup_python="$venv_python"

python_supported() {
    "$1" -c 'import sys, tkinter; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 13)))' \
        >/dev/null 2>&1
}

if ! "$venv_python" -c '' >/dev/null 2>&1; then
    setup_python=
    for candidate in python3.12 python3.13 python3.11 python3; do
        if python_supported "$candidate" && "$candidate" -c 'import ensurepip, venv' >/dev/null 2>&1; then
            setup_python="$candidate"
            break
        fi
    done

    if [ -z "$setup_python" ]; then
        printf '%s\n' 'Install Python 3.11–3.13 with venv and Tkinter (3.12 recommended). See the README.' >&2
        exit 1
    fi
elif ! python_supported "$venv_python"; then
    printf '%s\n' 'The project .venv needs Python 3.11–3.13 with Tkinter. See the README.' >&2
    exit 1
fi

printf '%s\n' 'Starting MakeThemd...'

if ! "$setup_python" -m makethemd.setup_env; then
    printf '%s\n' 'Could not set up the project environment. See the message above.' >&2
    exit 1
fi

if ! "$venv_python" -m makethemd.updater; then
    printf '%s\n' 'Downloader update failed. Starting with the installed packages.' >&2
fi

exec "$venv_python" -m makethemd
