"""Journal of catalog edits: one line per changed value (old and new), grouped into numbered operations.

Operation = one batch call; row operation number = '<operation>.<row>' (e.g. '17.3'). The journal lives in memory and,
when a path is given, in an append-only JSON-lines file, so it survives a restart and `undo_operation` works later."""
import json
import os
import threading
from datetime import datetime, timezone


class Journal:
    def __init__(self, s_pathIn: str = None):
        self.s_path = s_pathIn or None
        self._lock = threading.RLock()
        self._entries = []          # entry dicts, oldest first
        self._undone = {}           # op -> number of the undo operation
        self._operations = {}       # operation number -> {"tool", "ts", "db", "dry_run"}
        self._n_last = 0
        if self.s_path and os.path.isfile(self.s_path):
            self._load()

    def _load(self) -> None:
        with open(self.s_path, encoding="utf-8") as f:
            for s_line in f:
                s_line = s_line.strip()
                if not s_line:
                    continue
                try:
                    d = json.loads(s_line)
                except ValueError:
                    continue            # a half-written last line must not block the server
                self._ingest(d)

    def _ingest(self, d: dict) -> None:
        if "undone" in d:
            self._undone[d["undone"]] = d.get("by")
        elif "operation_start" in d:
            self._operations[d["operation_start"]] = {k: d.get(k) for k in ("tool", "ts", "db")}
            self._n_last = max(self._n_last, int(d["operation_start"]))
        else:
            self._entries.append(d)

    def _write(self, d: dict) -> None:
        if not self.s_path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.s_path)), exist_ok=True)
        with open(self.s_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    # ---- writing -------------------------------------------------------
    def new_operation(self, s_toolIn: str, s_dbIn: str = "") -> int:
        with self._lock:
            self._n_last += 1
            d = {"operation_start": self._n_last, "tool": s_toolIn, "db": s_dbIn,
                 "ts": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            self._ingest(d)
            self._write(d)
            return self._n_last

    def add(self, n_operationIn: int, n_rowIn: int, d_entryIn: dict) -> dict:
        """Adds an entry: {tool, kind, type, uuid, code, name, field, old, new, ...}; returns it with 'op' and 'ts'."""
        with self._lock:
            n_seq = sum(1 for e in self._entries if e["operation"] == n_operationIn) + 1
            d = {"operation": n_operationIn, "op": f"{n_operationIn}.{n_rowIn}", "seq": n_seq,
                 "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **d_entryIn}
            d.setdefault("db", self._operations.get(n_operationIn, {}).get("db", ""))
            self._ingest(d)
            self._write(d)
            return d

    def mark_undone(self, d_entryIn: dict, n_byIn: int) -> None:
        with self._lock:
            d = {"undone": self.eid(d_entryIn), "by": n_byIn}
            self._ingest(d)
            self._write(d)

    # ---- reading -------------------------------------------------------
    @staticmethod
    def eid(d_entryIn: dict) -> str:
        """Id of one entry: '<operation>.<row>#<seq>' (a row can hold several entries, e.g. a value and a name)."""
        return f"{d_entryIn['op']}#{d_entryIn['seq']}"

    def undone_by(self, s_idIn):
        """Operation that undid the entry (pass the entry dict or its eid), else None."""
        return self._undone.get(s_idIn if isinstance(s_idIn, str) else self.eid(s_idIn))

    def entries(self, s_refIn: str = "") -> list:
        """Entries of an operation ('17') or of one row ('17.3'); '' = all. Oldest first."""
        s_ref = str(s_refIn or "").strip()
        with self._lock:
            if not s_ref:
                return list(self._entries)
            if "." in s_ref:
                return [e for e in self._entries if e["op"] == s_ref]
            return [e for e in self._entries if str(e["operation"]) == s_ref]

    def operation_info(self, n_operationIn: int) -> dict:
        return self._operations.get(int(n_operationIn), {})

    def last_operation(self) -> int:
        return self._n_last

    def recent(self, n_limitIn: int = 50) -> list:
        """Latest operations (newest first): number, tool, time, changed entries, undone entries."""
        with self._lock:
            l_out = []
            for n in sorted(self._operations, reverse=True)[:n_limitIn]:
                l_e = [e for e in self._entries if e["operation"] == n]
                l_out.append({"operation": n, **{k: v for k, v in self._operations[n].items() if k != "db"},
                              "entries": len(l_e), "undone": sum(1 for e in l_e if self.eid(e) in self._undone)})
            return l_out
