"""Source trees on disk and the only code that resolves a caller's path.

Layout under the work root::

    pristine/<tb>   copied from the image at startup, never served
    live/<tb>       the running source, what agents read and patches touch
    scratch/<job>   per patch-test copies
    snapshots/<run> files saved before a patch is applied
    overrides/      generated compose overrides (they name the rebuilt service,
                    so they live outside the tree agents can read)

Every caller-supplied path goes through :func:`resolve`, which refuses
anything that could reach outside the live tree or reveal an original.
"""

from __future__ import annotations

import difflib
import re
import shutil
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from aegis.core.errors import NotFoundError, ValidationError

MAX_PATH_LEN = 300
MAX_FILE_BYTES = 1_000_000
MAX_LINES_PER_READ = 400
MAX_SEARCH_MATCHES = 100

_BACKUP_SUFFIXES = (".orig", ".rej", ".bak", "~", ".swp", ".tmp")
_SKIP_DIRS = frozenset({"node_modules", "__pycache__", "bin", "obj", "vendor", "build"})
_BINARY_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".webp", ".woff", ".woff2",
     ".ttf", ".eot", ".jar", ".zip", ".gz", ".pdf", ".dll", ".exe", ".so", ".pyc"}
)
_DRIVE = re.compile(r"^[A-Za-z]:")


class PathRejected(ValidationError):
    code = "PATH_REJECTED"
    http_status = 400


def check_relpath(rel: str) -> PurePosixPath:
    """Lexical checks that need no filesystem. Raises :class:`PathRejected`."""
    if not rel or len(rel) > MAX_PATH_LEN or "\x00" in rel or "\\" in rel:
        raise PathRejected("path not allowed")
    if rel.startswith("/") or _DRIVE.match(rel):
        raise PathRejected("path not allowed")
    for part in rel.split("/"):
        if part in ("", ".", "..") or part.startswith("."):
            raise PathRejected("path not allowed")
        if part.endswith(_BACKUP_SUFFIXES):
            raise PathRejected("path not allowed")
    return PurePosixPath(rel)


def _visible(rel_parts: tuple[str, ...]) -> bool:
    for part in rel_parts:
        if part.startswith(".") or part in _SKIP_DIRS or part.endswith(_BACKUP_SUFFIXES):
            return False
    return True


def unified_diff(rel: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
    )


class Workspace:
    def __init__(self, sources_root: Path, work_root: Path) -> None:
        self.sources_root = sources_root
        self.work_root = work_root
        self.pristine_root = work_root / "pristine"
        self.live_root = work_root / "live"
        self.scratch_root = work_root / "scratch"
        self.snapshot_root = work_root / "snapshots"
        self.override_root = work_root / "overrides"

    # ------------------------------------------------------------------ setup

    def init(self, testbeds: dict[str, str]) -> None:
        """``testbeds`` maps id -> directory name under the sources root.

        Pristine is refreshed from the image every boot; live is created when
        missing (a restart keeps a running, possibly broken, testbed intact).
        """
        for d in (self.pristine_root, self.live_root, self.scratch_root,
                  self.snapshot_root, self.override_root):
            d.mkdir(parents=True, exist_ok=True)
        for tb_id, dirname in testbeds.items():
            src = self.sources_root / dirname
            if not src.is_dir():
                continue
            dst = self.pristine_root / tb_id
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst, symlinks=False, ignore=shutil.ignore_patterns(".git"))
            if not (self.live_root / tb_id).exists():
                self.restore_live(tb_id)
        for stale in self.scratch_root.iterdir():
            shutil.rmtree(stale, ignore_errors=True)

    def pristine(self, tb: str) -> Path:
        return self.pristine_root / tb

    def live(self, tb: str) -> Path:
        return self.live_root / tb

    def restore_live(self, tb: str) -> None:
        if not self.pristine(tb).is_dir():
            return  # not shipped in this image: nothing to restore
        dst = self.live(tb)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(self.pristine(tb), dst, symlinks=False)

    # ---------------------------------------------------------------- resolve

    def resolve(self, tb: str, rel: str, *, must_exist: bool = True) -> Path:
        """Map a caller path to a file inside ``live/<tb>`` or refuse."""
        parts = check_relpath(rel).parts
        root = self.live(tb).resolve()
        cur = root
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                raise PathRejected("path not allowed")
        full = cur.resolve()
        if not full.is_relative_to(root):
            raise PathRejected("path not allowed")
        if must_exist and not full.is_file():
            raise NotFoundError("no such file")
        return full

    # ------------------------------------------------------------------ reads

    def iter_files(self, tb: str, under: str | None = None) -> Iterator[str]:
        root = self.live(tb)
        base = root / under if under else root
        if not base.is_dir():
            return
        for p in sorted(base.rglob("*")):
            rel_parts = p.relative_to(root).parts
            if not _visible(rel_parts) or p.is_symlink() or not p.is_file():
                continue
            if p.suffix.lower() in _BINARY_SUFFIXES or p.stat().st_size > MAX_FILE_BYTES:
                continue
            yield "/".join(rel_parts)

    def tree(self, tb: str, under: str | None = None) -> list[str]:
        return list(self.iter_files(tb, under))

    def read_text(self, tb: str, rel: str) -> str:
        path = self.resolve(tb, rel)
        if path.stat().st_size > MAX_FILE_BYTES:
            raise PathRejected("file too large")
        return path.read_text(encoding="utf-8", errors="replace")

    def read_window(
        self, tb: str, rel: str, start: int, end: int | None
    ) -> tuple[int, int, int, str]:
        lines = self.read_text(tb, rel).splitlines()
        total = len(lines)
        start = max(1, start)
        end = min(total, end if end is not None else start + MAX_LINES_PER_READ - 1)
        end = min(end, start + MAX_LINES_PER_READ - 1)
        if total == 0:
            return 1, 0, 0, ""
        if start > total:
            raise ValidationError("start is past the end of the file")
        return start, end, total, "\n".join(lines[start - 1 : end])

    def search(self, tb: str, pattern: str, under: str | None = None) -> list[tuple[str, int, str]]:
        """Literal substring search. No regex, so a caller cannot ReDoS us."""
        out: list[tuple[str, int, str]] = []
        for rel in self.iter_files(tb, under):
            try:
                text = (self.live(tb) / rel).read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if pattern in line:
                    out.append((rel, n, line[:300]))
                    if len(out) >= MAX_SEARCH_MATCHES:
                        return out
        return out

    # ----------------------------------------------------------------- writes

    def write_live(self, tb: str, rel: str, text: str) -> None:
        path = self.resolve(tb, rel)
        # newline="" keeps LF: these files are copied into Linux images.
        path.write_text(text, encoding="utf-8", newline="")

    def pristine_text(self, tb: str, rel: str) -> str:
        check_relpath(rel)
        return (self.pristine(tb) / rel).read_text(encoding="utf-8", errors="replace")

    def dir_matches_pristine(self, tb: str, rel_dir: str) -> bool:
        a, b = self.live(tb) / rel_dir, self.pristine(tb) / rel_dir
        files_a = {p.relative_to(a) for p in a.rglob("*") if p.is_file()}
        files_b = {p.relative_to(b) for p in b.rglob("*") if p.is_file()}
        if files_a != files_b:
            return False
        return all((a / f).read_bytes() == (b / f).read_bytes() for f in files_a)

    # -------------------------------------------------------------- snapshots

    def snapshot(self, run_id: str, tb: str, rels: list[str]) -> None:
        # A second apply in the same run keeps the first copy of each file:
        # rollback must restore the state before any patch, not after the first.
        dst = self.snapshot_root / run_id
        for rel in rels:
            target = dst / rel
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.resolve(tb, rel), target)

    def restore_snapshot(self, run_id: str, tb: str) -> list[str]:
        src = self.snapshot_root / run_id
        if not src.is_dir():
            raise NotFoundError("no snapshot for this run")
        rels = ["/".join(p.relative_to(src).parts) for p in src.rglob("*") if p.is_file()]
        for rel in rels:
            shutil.copy2(src / rel, self.resolve(tb, rel))
        return rels

    def clear_snapshots(self) -> None:
        for d in self.snapshot_root.iterdir():
            shutil.rmtree(d, ignore_errors=True)

    # ---------------------------------------------------------------- scratch

    def scratch(self, job_id: str) -> Path:
        d = self.scratch_root / job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def drop_scratch(self, job_id: str) -> None:
        shutil.rmtree(self.scratch_root / job_id, ignore_errors=True)
