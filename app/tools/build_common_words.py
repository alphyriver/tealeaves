#!/usr/bin/env python3
"""Build tealeaves/privacy/common_words.txt from SCOWL (http://wordlist.aspell.net/), for the anonymiser (#56).

The list is the most common English words: SCOWL's english-words.10 (the 1,000 most common words of Moby Words II
and more), lower case, letters only, three or more of them, without the words that are also common names: those in
SCOWL's proper-name lists up to size 50 (Bill, Dawn, Summer) and a few given names and surnames that SCOWL counts
as words (NAME_WORDS). A Presidio or sweep find that is on the list is never saved or matched; contacts' own names
don't use the list.

Usage: python3 app/tools/build_common_words.py path/to/scowl-2020.12.07 > app/tealeaves/privacy/common_words.txt
"""
import glob
import os
import re
import sys

NOTICE = """\
# The most common English words, from SCOWL 2020.12.07 (english-words.10, without common names),
# built by app/tools/build_common_words.py. A Presidio or local-model find that is one of these words is never
# saved or matched by the anonymiser (#56). Contacts' names are matched whatever this list says.
#
# SCOWL's notice, as its licence asks:
#   Copyright 2000-2018 by Kevin Atkinson
#
#   Permission to use, copy, modify, distribute and sell these word
#   lists, the associated scripts, the output created from the scripts,
#   and its documentation for any purpose is hereby granted without fee,
#   provided that the above copyright notice appears in all copies and
#   that both that copyright notice and this permission notice appear in
#   supporting documentation. Kevin Atkinson makes no representations
#   about the suitability of this array for any purpose. It is provided
#   "as is" without express or implied warranty.
#
#   The 10 level is built from the Moby (TM) Words II package, which was placed in the public domain, and
#   Brian Kelk's UK English Wordlist with Frequency Classification. Full details: SCOWL's Copyright file.
"""


# Common names that SCOWL lists as words at size 10 and not as proper names up to size 50. Other such words (may,
# mark, hope, faith) are left to the anonymiser's own COMMON_WORDS, as before.
NAME_WORDS = {"grant", "guy", "king", "page"}


def read(path: str) -> list[str]:
    with open(path, encoding="latin-1") as f:
        return f.read().split()


def build(scowl_dir: str) -> list[str]:
    final = os.path.join(scowl_dir, "final")
    words = {w for w in read(os.path.join(final, "english-words.10")) if re.fullmatch(r"[a-z]{3,}", w)}
    names = {w.lower() for p in glob.glob(os.path.join(final, "*proper-names.*"))
             if int(p.rsplit(".", 1)[1]) <= 50 for w in read(p)}
    return sorted(words - names - NAME_WORDS)


if __name__ == "__main__":
    sys.stdout.write(NOTICE + "\n".join(build(sys.argv[1])) + "\n")
