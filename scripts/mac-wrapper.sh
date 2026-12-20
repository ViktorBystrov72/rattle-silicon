#!/bin/sh
# TestDecide/Rattle supplies just PATH and the absolute path to main.rt.
set -eu
[ "$#" -eq 1 ] || { echo "expected one main.rt" >&2; exit 2; }
case "$1" in
    /*/main.rt) ;;
    *) echo "expected an absolute path to main.rt" >&2; exit 2 ;;
esac
scripts=$(CDPATH= cd -P -- "$(/usr/bin/dirname "$0")" && pwd)
exec /usr/bin/python3 -I -B "$scripts/verify.py" --wrapper "$1"
