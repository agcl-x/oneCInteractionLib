"""String normalisation for comparing 1C names/values typed by people or by an LLM (typos in script, NBSP, '42.0' vs '42')."""
import difflib
import re
from decimal import Decimal, InvalidOperation

# Latin letters that look like Cyrillic ones (case-aware, applied before casefold).
_LAT2CYR = str.maketrans("ABCEHIKMOPTXYaceiopxy", "АВСЕНІКМОРТХУасеіорху")
_INVISIBLE = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
_APOSTROPHES = re.compile("[\u02bc\u2019\u2018\u02b9\u2032`\u00b4]")
_NUMBER = re.compile(r"^[+-]?\d+([.,]\d+)?$")


def norm(s_valueIn) -> str:
    """Canonical form for comparison only (never written to 1C)."""
    s = _INVISIBLE.sub("", str(s_valueIn if s_valueIn is not None else "")).replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    s = _APOSTROPHES.sub("'", s).translate(_LAT2CYR).casefold().replace("ё", "е")
    if _NUMBER.match(s):
        try:
            d = Decimal(s.replace(",", "."))
            s = format(d.normalize(), "f") if d else "0"
        except InvalidOperation:
            pass
    return s


def similarity(s_aIn, s_bIn) -> float:
    return difflib.SequenceMatcher(None, norm(s_aIn), norm(s_bIn)).ratio()


def closest(s_valueIn, l_candidatesIn, n_limitIn: int = 5, n_minRatioIn: float = 0.6) -> list:
    """Candidates (original spelling, deduplicated) most similar to s_valueIn, best first."""
    l_scored = {}
    for s_c in l_candidatesIn:
        n = similarity(s_valueIn, s_c)
        if n >= n_minRatioIn and s_c not in l_scored:
            l_scored[s_c] = n
    return sorted(l_scored, key=lambda s: -l_scored[s])[:n_limitIn]
