"""Join Sorani words that a translator returned in pieces.

Both translators sometimes answer in an old spelling: ە is written as ه with a
space after it, so "وەزارەتی" arrives as "وه زاره تی". Which spaces belong inside
a word is decided with sorani_words.txt, the words of earlier Sorani news and how
often each was used. Text that is written normally is returned unchanged.
"""
import math
import re
from functools import lru_cache
from pathlib import Path

LETTER = r"[^\W\d_]"
PIECE = re.compile(r"ه(?!\w)")
# Pieces that may be one word: each ends in ه and is followed by a single space.
RUN = re.compile(rf"(?:{LETTER}*ه )*{LETTER}+")
MAX_PIECES = 8
UNKNOWN = -13.0
PER_LETTER = -1.5
PER_WORD = 2.0


def _fold(word):
    return word.replace("ڕ", "ر")


@lru_cache(maxsize=1)
def _words():
    rows = [line.split() for line in
            Path(__file__).with_name("sorani_words.txt").read_text(encoding="utf-8").splitlines()]
    total = math.log(sum(int(count) for _, count in rows))
    return {_fold(word): (word, math.log(int(count)) - total) for word, count in rows}


def _score(word):
    known = _words().get(_fold(word))
    return known if known else (word, UNKNOWN + PER_LETTER * len(word))


def _join(match):
    pieces = [re.sub("ه$", "ە", piece) for piece in match.group().split(" ")]
    best = [(0.0, [])]
    for end in range(1, len(pieces) + 1):
        options = []
        for start in range(max(0, end - MAX_PIECES), end):
            word, score = _score("".join(pieces[start:end]))
            options.append((best[start][0] + score + PER_WORD, best[start][1] + [word]))
        best.append(max(options, key=lambda option: option[0]))
    return " ".join(best[-1][1])


def join_pieces(text):
    if len(PIECE.findall(text)) < 3:
        return text
    return RUN.sub(_join, text.replace("ه\u200c", "ه "))
