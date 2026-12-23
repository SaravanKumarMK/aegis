"""Where the breaker's record lives until the run is closed.

Nothing in this module is reachable from a source endpoint: the vault root is
a separate volume and every source path is resolved inside the live tree.
The only reader is :meth:`Vault.reveal`, which refuses until :meth:`close`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from aegis.contracts.testbed import Reveal
from aegis.core.errors import DomainError, NotFoundError, ValidationError

_RUN_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


class RevealRefused(DomainError):
    code = "RUN_NOT_CLOSED"
    http_status = 409


class Vault:
    def __init__(self, root: Path) -> None:
        self.root = root

    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        if not _RUN_ID.match(run_id):
            raise ValidationError("bad run id")
        return self.root / f"{run_id}.json"

    def write(self, run_id: str, record: dict[str, Any]) -> None:
        body = {**record, "run_id": run_id, "closed": False}
        self._path(run_id).write_text(json.dumps(body), encoding="utf-8")

    def exists(self, run_id: str) -> bool:
        return self._path(run_id).is_file()

    def _load(self, run_id: str) -> dict[str, Any]:
        path = self._path(run_id)
        if not path.is_file():
            raise NotFoundError("no break recorded for this run")
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def has_open(self) -> bool:
        return any(
            not json.loads(p.read_text(encoding="utf-8")).get("closed", False)
            for p in self.root.glob("*.json")
        )

    def close(self, run_id: str) -> None:
        data = self._load(run_id)
        data["closed"] = True
        self._path(run_id).write_text(json.dumps(data), encoding="utf-8")

    def reveal(self, run_id: str) -> Reveal:
        data = self._load(run_id)
        if not data.get("closed"):
            raise RevealRefused("the run is still open")
        return Reveal(
            service=data["service"], file=data["file"], fault_type=data["fault_type"],
            description=data["description"], diff=data["diff"], method=data["method"],
            attempts=int(data["attempts"]),
        )

    def clear(self) -> None:
        for p in self.root.glob("*.json"):
            p.unlink(missing_ok=True)
