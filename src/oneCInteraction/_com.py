"""Small helpers shared by managers: JSON-safe conversion of COM values, query limits, dates."""
import re
from datetime import datetime, timezone

from .errors import ValidationError

N_DEFAULT_LIMIT = 1000   # upper bound for any selection unless the caller asks for less
N_MAX_LIMIT = 10000      # hard ceiling even if the caller asks for more


def clamp_limit(n_limitIn, n_defaultIn: int = N_DEFAULT_LIMIT) -> int:
    """Returns a safe positive row limit (default if None, never above N_MAX_LIMIT)."""
    if n_limitIn is None:
        return n_defaultIn
    try:
        n = int(n_limitIn)
    except (TypeError, ValueError):
        raise ValidationError(f"Ліміт рядків має бути числом, отримано: {n_limitIn!r}")
    if n < 1:
        raise ValidationError("Ліміт рядків має бути більше 0.")
    return min(n, N_MAX_LIMIT)


def escape_like(s_textIn: str, s_escapeIn: str = "~") -> str:
    """Escapes LIKE (ПОДОБНО) wildcards so user text matches literally. Use with СПЕЦСИМВОЛ "~"."""
    s = str(s_textIn or "").replace(s_escapeIn, s_escapeIn * 2)
    for ch in "%_[]^":
        s = s.replace(ch, s_escapeIn + ch)
    return s


def com_date(dt_in: datetime) -> datetime:
    """Keeps the wall-clock time when passing a datetime to 1C (same trick as OrdersManager.push)."""
    return dt_in.replace(tzinfo=timezone.utc)


def to_simple(c_v8, c_valIn):
    """Converts a value returned by 1C into a JSON-serialisable one (str/int/float/bool/ISO date/None)."""
    if c_valIn is None or isinstance(c_valIn, (bool, int, float, str)):
        return c_valIn
    if hasattr(c_valIn, "year") and hasattr(c_valIn, "month"):
        if c_valIn.year <= 1:
            return None
        try:
            return datetime(c_valIn.year, c_valIn.month, c_valIn.day,
                            getattr(c_valIn, "hour", 0), getattr(c_valIn, "minute", 0),
                            getattr(c_valIn, "second", 0)).isoformat()
        except Exception:
            return str(c_valIn)
    if hasattr(c_valIn, "__float__") and not hasattr(c_valIn, "IsEmpty"):
        return float(c_valIn)  # Decimal / pywin32 currency
    try:
        return str(c_v8.String(c_valIn))  # reference / enum -> presentation
    except Exception:
        return str(c_valIn)


def uuid_of(c_v8, c_refIn) -> str:
    """UUID of a 1C reference as lower-case string ('' for empty reference)."""
    if c_refIn is None or c_refIn.IsEmpty():
        return ""
    return str(c_v8.String(c_refIn.UUID())).lower()


_RE_STRINGS = re.compile(r'"[^"]*"')
_RE_COMMENTS = re.compile(r"//[^\n]*")
_RE_FORBIDDEN = re.compile(
    r"\b(УНИЧТОЖИТЬ|УДАЛИТЬ|ПОМЕСТИТЬ|DROP|DELETE|INTO|PUT|ИНДЕКСИРОВАТЬ|INDEX)\b", re.IGNORECASE)
_RE_SELECT_HEAD = re.compile(
    r"^\s*(ВЫБРАТЬ|SELECT)(\s+(РАЗРЕШЕННЫЕ|ALLOWED))?(\s+(РАЗЛИЧНЫЕ|DISTINCT))?(\s+(ПЕРВЫЕ|TOP)\s+(\d+))?",
    re.IGNORECASE)


def sanitize_select(s_queryIn: str, n_limitIn: int) -> str:
    """Accepts exactly one SELECT; rejects writes/temp tables/multiple queries; forces TOP n_limitIn on the first SELECT."""
    s_clean = _RE_COMMENTS.sub("", s_queryIn or "")
    s_noStr = _RE_STRINGS.sub('""', s_clean)
    m = _RE_SELECT_HEAD.match(s_noStr)
    if not m:
        raise ValidationError("Дозволені лише запити, що починаються з ВЫБРАТЬ (SELECT).")
    if ";" in s_noStr:
        raise ValidationError("Кілька запитів через ';' заборонені.")
    m_bad = _RE_FORBIDDEN.search(s_noStr)
    if m_bad:
        raise ValidationError(f"Заборонене ключове слово в запиті: {m_bad.group(1)}.")
    s_head = (m.group(1) + (m.group(2) or "") + (m.group(4) or "")
              + f" ПЕРВЫЕ {min(int(m.group(8)), n_limitIn) if m.group(8) else n_limitIn}")
    # head is matched on s_noStr, but string literals are same-length-agnostic only before the head, so re-match on s_clean
    m2 = _RE_SELECT_HEAD.match(s_clean)
    return s_head + s_clean[m2.end():]
