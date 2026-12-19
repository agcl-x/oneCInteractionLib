"""Tiny fake of the 1C COM object, so tests never touch a real database."""
import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

from oneCInteraction import Connection


class FakeRef:
    def __init__(self, s_name="ref", b_empty=False, s_uuid="11111111-1111-1111-1111-111111111111"):
        self.s_name, self.b_empty, self.s_uuid = s_name, b_empty, s_uuid

    def IsEmpty(self):
        return self.b_empty

    def UUID(self):
        return self.s_uuid

    def __str__(self):
        return self.s_name


class FakeResult:
    def __init__(self, l_rows):
        self.l_rows = l_rows

    def IsEmpty(self):
        return not self.l_rows

    @property
    def Columns(self):
        l_names = list(self.l_rows[0].keys()) if self.l_rows else []
        c = MagicMock()
        c.Count.return_value = len(l_names)
        c.Get.side_effect = lambda i: MagicMock(Name=l_names[i])
        return c

    def Select(self):
        c_self = self

        class Sel:
            def __init__(self):
                self.i = -1

            def Next(self):
                self.i += 1
                return self.i < len(c_self.l_rows)

            def __getattr__(self, s_name):
                return c_self.l_rows[self.i][s_name]
        return Sel()


class FakeV8:
    """c_v8 stand-in: every Query returns `l_rows`; the last query text/params are kept for assertions."""

    def __init__(self, l_rows=None):
        # l_rows: list returned for every query, or callable (text, params) -> list
        self.l_rows = l_rows if callable(l_rows) else (l_rows or [])
        self.l_queries = []
        self.Catalogs = MagicMock()
        self.Documents = MagicMock()
        self.Enums = MagicMock()
        self.Метаданные = MagicMock()
        self.DocumentWriteMode = MagicMock()

    def found(self, *names):
        """Makes Catalogs.<name>.FindByCode/FindByDescription return a non-empty FakeRef."""
        for s_name in names:
            c = getattr(self.Catalogs, s_name)
            c_ref = MagicMock()
            c_ref.IsEmpty.return_value = False
            c_ref.UUID.return_value = "33333333-3333-3333-3333-333333333333"
            c.FindByCode.return_value = c.FindByDescription.return_value = c_ref

    def NewObject(self, s_name, *args):
        c_fake = self
        if s_name != "Query":
            return MagicMock()

        class Query:
            def __init__(self):
                self.Text, self.d_params = "", {}

            def SetParameter(self, k, v):
                self.d_params[k] = v

            def Execute(self):
                c_fake.l_queries.append((self.Text, self.d_params))
                return FakeResult(c_fake.l_rows(self.Text, self.d_params) if callable(c_fake.l_rows) else c_fake.l_rows)
        return Query()

    def String(self, c_val):
        return str(c_val)


def make_conn(l_rows=None, **kw) -> Connection:
    c = Connection("fake_path", **kw)
    c.c_v8 = FakeV8(l_rows)
    return c
