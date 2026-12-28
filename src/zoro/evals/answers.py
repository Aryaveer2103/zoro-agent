"""How eval scorers compare a model's answer (D129.5): Unicode-normalised, never reworded.

NFKC folds compatibility forms (fullwidth digits, no-break spaces, ligatures); every hyphen and
dash variant then becomes an ASCII hyphen-minus. Only the answer is normalised: frozen task
patterns are compared as written (each one that names a Unicode dash also accepts "-").
"""

import unicodedata

# U+2010 hyphen, U+2011 non-breaking hyphen, U+2012 figure dash, U+2013 en dash, U+2014 em dash,
# U+2015 horizontal bar, U+2212 minus sign, U+2E3A/U+2E3B two- and three-em dash, U+FE58 small em
# dash, U+FE63 small hyphen-minus, U+FF0D fullwidth hyphen-minus.
DASHES = frozenset("‐‑‒–—―−⸺⸻﹘﹣－")
_TO_HYPHEN = str.maketrans(dict.fromkeys(DASHES, "-"))


def normalize_answer(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_TO_HYPHEN)
