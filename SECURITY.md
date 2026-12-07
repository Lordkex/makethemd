# Security policy

## Supported versions

MakeThemd has no numbered releases yet. Security fixes go into the `main` branch only, so
please check that the problem still exists on the latest `main` before you report it.

## Reporting a vulnerability

**Please don't open a public issue for a security problem.** Report it privately instead:

1. Go to the repository's **Security** tab.
2. Click **Report a vulnerability**.
3. Describe the problem: what an attacker can do, the steps or input that trigger it (a file, a
   link, a link list), and the operating system and commit you tested on.

This is a volunteer project, so replies are best effort. You should hear back within a few
weeks. Once a fix is ready, it's merged into `main` and the report can be published as a
security advisory, with credit to you if you want it.

## Scope

In scope: the code in this repository, including the desktop app (`makethemd/`), the launchers
(`makethemd.sh`, `makethemd.bat`) and the modified MarkItDown package (`packages/markitdown/`).
Examples that matter here are crafted files or links that make the app write outside the output
folder, run commands, or fetch from hosts it shouldn't.

Out of scope, please report these to the project concerned:

- Problems in the original [MarkItDown](https://github.com/microsoft/markitdown) that this fork
  didn't change.
- Problems in dependencies such as yt-dlp, Whisper, PaddleOCR, Flet or ffmpeg.
- The external [FDOWN](https://fdown.tools/) service used as a Facebook fallback.
