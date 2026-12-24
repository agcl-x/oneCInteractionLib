"""Pairs of cards that were checked and are NOT duplicates (e.g. the same model of different brands). A JSON file when a path is set, otherwise memory.

merge_products and replace_product_in_documents refuse such a pair (reason_code marked_not_duplicates) unless the item carries
ignore_not_duplicate_mark=true."""
import json
import os
import threading
from datetime import datetime


class NotDuplicates:
    def __init__(self, s_pathIn=None):
        self.s_path = s_pathIn or None
        self._lock = threading.Lock()
        self._mem = {}

    @staticmethod
    def _key(s_aIn: str, s_bIn: str) -> str:
        return "|".join(sorted((s_aIn, s_bIn)))

    def _read(self) -> dict:
        if not self.s_path:
            return self._mem
        if not os.path.isfile(self.s_path):
            return {}
        with open(self.s_path, encoding="utf-8") as f:
            return json.load(f)

    def _write(self, d_in: dict) -> None:
        if not self.s_path:
            self._mem = d_in
            return
        s_tmp = self.s_path + ".tmp"
        with open(s_tmp, "w", encoding="utf-8") as f:
            json.dump(d_in, f, ensure_ascii=False, indent=1)
        os.replace(s_tmp, self.s_path)

    def has(self, s_aIn: str, s_bIn: str) -> bool:
        with self._lock:
            return self._key(s_aIn, s_bIn) in self._read()

    def entries(self) -> list:
        with self._lock:
            return list(self._read().values())

    def add(self, s_aIn: str, s_bIn: str, s_reasonIn: str = "") -> bool:
        with self._lock:
            d = dict(self._read())
            s_k = self._key(s_aIn, s_bIn)
            if s_k in d:
                return False
            d[s_k] = {"code_a": min(s_aIn, s_bIn), "code_b": max(s_aIn, s_bIn), "reason": s_reasonIn, "time": datetime.now().isoformat(timespec="seconds")}
            self._write(d)
            return True

    def remove(self, s_aIn: str, s_bIn: str) -> bool:
        with self._lock:
            d = dict(self._read())
            if d.pop(self._key(s_aIn, s_bIn), None) is None:
                return False
            self._write(d)
            return True
