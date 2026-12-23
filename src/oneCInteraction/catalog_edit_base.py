"""Helpers shared by catalog_edit and catalog_merge (plans, value comparison, variety names)."""
from ._normalize import norm
from .errors import OneCError


def _s(c_in) -> str:
    return str(c_in if c_in is not None else "").strip()


def _view(d_nodeIn: dict) -> dict:
    return {"code": d_nodeIn.get("code", ""), "name": d_nodeIn.get("name", ""), "uuid": d_nodeIn.get("uuid", "")}


def _vkey(c_vIn):
    """Comparable form of a property value (descriptor dict, scalar or None)."""
    if c_vIn is None or c_vIn == "":
        return None
    if isinstance(c_vIn, dict):
        return ("ref", c_vIn.get("uuid"))
    if isinstance(c_vIn, bool):
        return ("b", c_vIn)
    if isinstance(c_vIn, (int, float)):
        return ("n", float(c_vIn))
    return ("s", norm(c_vIn))


def _vtext(c_vIn) -> str:
    if c_vIn is None:
        return ""
    if isinstance(c_vIn, dict):
        return c_vIn.get("name", "")
    if isinstance(c_vIn, bool):
        return "Так" if c_vIn else "Ні"
    if isinstance(c_vIn, float) and c_vIn == int(c_vIn):
        return str(int(c_vIn))
    return str(c_vIn)


def _vview(c_vIn):
    return {"code": c_vIn.get("code", ""), "uuid": c_vIn.get("uuid", ""), "name": c_vIn.get("name", "")} if isinstance(c_vIn, dict) else c_vIn


def variety_name(l_pairsIn: list, s_oldNameIn: str = "", l_oldPairsIn: list = None) -> str:
    """Name of a variety from [(property uuid, property name, value text)]. When the old name is exactly the old pairs
    joined by ', ' in some order, that order is kept (changed values replaced in place, removed ones dropped, new ones
    appended); otherwise the pairs are sorted by property name like `add_variety` does. Properties are told apart by
    uuid because the base has several properties with the same name ('Розмір')."""
    if l_oldPairsIn:
        l_fmt = [f"{n}: {v}" for _, n, v in l_oldPairsIn]
        l_pos = sorted((s_oldNameIn.find(s), i) for i, s in enumerate(l_fmt))
        if all(p >= 0 for p, _ in l_pos) and ", ".join(l_fmt[i] for _, i in l_pos) == s_oldNameIn:
            l_order = [l_oldPairsIn[i][0] for _, i in l_pos]
            d_new = {u: (n, v) for u, n, v in l_pairsIn}
            l_keep = [(n, v) for u in l_order if u in d_new for n, v in [d_new[u]]]
            l_keep += [(n, v) for u, n, v in l_pairsIn if u not in l_order]
            return ", ".join(f"{n}: {v}" for n, v in l_keep)
    return ", ".join(f"{n}: {v}" for _, n, v in sorted(l_pairsIn, key=lambda t: norm(t[1])))


def rename_in_name(s_nameIn: str, s_oldIn: str, s_newIn: str):
    """(new name, '') with only the old value's text replaced (a whole token: not inside a longer word/number), or (None, reason):
    reason 'absent' when the old text is not in the name (a hand-written name), 'ambiguous' when it occurs more than once."""
    import re
    if not s_oldIn:
        return None, "absent"
    for n_flags in (0, re.IGNORECASE):
        c_pat = re.compile(r"(?<!\w)" + re.escape(s_oldIn) + r"(?!\w)", n_flags)
        n = len(c_pat.findall(s_nameIn))
        if n == 1:
            return c_pat.sub(lambda m: s_newIn, s_nameIn, count=1), ""
        if n > 1:
            return None, "ambiguous"
    return None, "absent"


class RowError(OneCError):
    """A failure of one row with its own reason_code (period_closed, negative_stock, stock_check_failed, ...)."""
    def __init__(self, s_codeIn: str, s_msgIn: str):
        super().__init__(s_msgIn)
        self.code = s_codeIn


class _Plan:
    def __init__(self, s_statusIn="ok", s_reasonIn="", s_codeIn="", d_rowIn=None, l_changesIn=None):
        self.status, self.reason, self.code = s_statusIn, s_reasonIn, s_codeIn
        self.row, self.changes = d_rowIn or {}, l_changesIn or []

    @staticmethod
    def refuse(s_statusIn: str, s_codeIn: str, s_reasonIn: str, **kw):
        return _Plan(s_statusIn, s_reasonIn, s_codeIn, kw)
