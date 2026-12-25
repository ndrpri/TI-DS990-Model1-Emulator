#!/bin/zsh
cd -- "${0:A:h}" || exit 1
exec python3 prove/browser.py --porta 0 --apri
