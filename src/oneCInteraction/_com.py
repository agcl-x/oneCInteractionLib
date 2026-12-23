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


def type_of(c_v8, c_valIn):
    """1C type of a value. Through the COM connector the global function is not always exposed as `TypeOf`, so the Russian name is tried too.
    Raises AttributeError when neither exists (callers must have a fallback)."""
    for s_name in ("TypeOf", "ТипЗнч"):
        try:
            f = getattr(c_v8, s_name)
        except Exception:  # noqa: BLE001  a COM dispatch raises com_error / AttributeError for an unknown name
            continue
        return f(c_valIn)
    raise AttributeError("У COM-з'єднанні немає ні TypeOf, ні ТипЗнч.")


def has_member(c_objIn, *l_namesIn) -> list:
    """Names (of those given) that the COM object exposes; nothing is called, only looked up."""
    l_hit = []
    for s_name in l_namesIn:
        try:
            getattr(c_objIn, s_name)
            l_hit.append(s_name)
        except Exception:  # noqa: BLE001
            pass
    return l_hit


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


_RE_FORBIDDEN = re.compile(
    r"\b(УНИЧТОЖИТЬ|УДАЛИТЬ|ПОМЕСТИТЬ|DROP|DELETE|INTO|PUT|ИНДЕКСИРОВАТЬ|INDEX)\b", re.IGNORECASE)
_RE_SELECT_HEAD = re.compile(
    r"(ВЫБРАТЬ|SELECT)(\s+(РАЗРЕШЕННЫЕ|ALLOWED))?(\s+(РАЗЛИЧНЫЕ|DISTINCT))?(\s+(ПЕРВЫЕ|TOP)\s+(\d+))?",
    re.IGNORECASE)
_RE_UNION = re.compile(r"(ОБЪЕДИНИТЬ|UNION)(\s+(ВСЕ|ALL))?\s*$", re.IGNORECASE)


def _strip_comments_mask_strings(s_in: str):
    """Single left-to-right pass: returns (text without // comments, same text with string literals blanked).
    String literals are scanned first, so '//' inside "http://x" is not a comment; "" inside a literal is an escaped quote."""
    l_clean, l_masked, i, n = [], [], 0, len(s_in)
    while i < n:
        ch = s_in[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if s_in[j] == '"':
                    if j + 1 < n and s_in[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise ValidationError("Незакритий рядковий літерал у запиті.")
            l_clean.append(s_in[i:j + 1])
            l_masked.append('"' + "x" * (j - i - 1) + '"')
            i = j + 1
        elif ch == "/" and s_in.startswith("//", i):
            j = s_in.find("\n", i)
            i = n if j < 0 else j   # keep the newline
        else:
            l_clean.append(ch)
            l_masked.append(ch)
            i += 1
    return "".join(l_clean), "".join(l_masked)


def sanitize_select(s_queryIn: str, n_limitIn: int) -> str:
    """Accepts exactly one SELECT; rejects writes/temp tables/multiple queries; forces TOP n_limitIn on the main SELECT
    and on every part joined by UNION (ОБЪЕДИНИТЬ), so the 1C server never builds more than n_limitIn rows per part."""
    s_clean, s_masked = _strip_comments_mask_strings(s_queryIn or "")
    if not _RE_SELECT_HEAD.match(s_masked.lstrip()):
        raise ValidationError("Дозволені лише запити, що починаються з ВЫБРАТЬ (SELECT).")
    if ";" in s_masked:
        raise ValidationError("Кілька запитів через ';' заборонені.")
    m_bad = _RE_FORBIDDEN.search(s_masked)
    if m_bad:
        raise ValidationError(f"Заборонене ключове слово в запиті: {m_bad.group(1)}.")
    # find the top-level SELECT heads: the first one and every one that follows ОБЪЕДИНИТЬ [ВСЕ]
    l_heads, n_depth, i = [], 0, 0
    while i < len(s_masked):
        ch = s_masked[i]
        if ch == "(":
            n_depth += 1
        elif ch == ")":
            n_depth -= 1
        elif n_depth == 0 and (i == 0 or not (s_masked[i - 1].isalnum() or s_masked[i - 1] == "_")):
            m = _RE_SELECT_HEAD.match(s_masked, i)
            if m and (not l_heads or _RE_UNION.search(s_masked[:i])) and (not l_heads or l_heads[-1][1] <= i):
                l_heads.append((i, m.end(), m))
                i = m.end()
                continue
        i += 1
    s_out, n_pos = [], 0
    for n_start, n_end, m in l_heads:
        n_top = min(int(m.group(8)), n_limitIn) if m.group(8) else n_limitIn
        s_head = m.group(1) + (m.group(2) or "") + (m.group(4) or "") + f" ПЕРВЫЕ {n_top}"
        s_out += [s_clean[n_pos:n_start], s_head]
        n_pos = n_end
    s_out.append(s_clean[n_pos:])
    return "".join(s_out)
