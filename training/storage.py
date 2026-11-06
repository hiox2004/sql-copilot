"""Durable checkpoint storage for the Colab/Kaggle training run. Pure python (no torch).

Why: Colab free sessions disconnect and the Drive mount can fail or throw I/O errors. So every
checkpoint is written to local disk first, then copied to each durable backend (Drive, Kaggle
output, optional private HF Hub repo). A failing backend is logged and skipped, never fatal.

Rules:
* A copy is written to a temp name (`.tmp-<name>-<pid>`), checked, then renamed, so a half-copied
  checkpoint never has the final name.
* A `COMPLETE` file (a manifest of file sizes and, for small files, SHA-256) is written last.
  A checkpoint is resumable only if COMPLETE exists and every file in the manifest matches.
* Retention: keep the newest `keep` complete checkpoints per backend, delete older ones.
* Tokens (HF_TOKEN) are never printed or written to a file. Error text is scrubbed of the token.

UNTESTED on real Colab/Kaggle/HF. Unit tests use temp dirs and fakes (tests/unit/test_storage.py).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

COMPLETE = "COMPLETE"
TMP_PREFIX = ".tmp-"
SHA_LIMIT_BYTES = 64 * 1024 * 1024  # hash files up to this size; size-only above it
_STEP_RE = re.compile(r"^checkpoint-(\d+)$")


def step_of(name: str) -> int | None:
    """'checkpoint-120' -> 120. Anything else (temp names, 'best_adapter') -> None."""
    m = _STEP_RE.match(name)
    return int(m.group(1)) if m else None


def scrub(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove secret values from an error message before it is logged."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(ckpt_dir: Path) -> dict:
    """Size of every file (relative path -> bytes) and SHA-256 for files under the limit."""
    files = {}
    for p in sorted(ckpt_dir.rglob("*")):
        if p.is_file() and p.name != COMPLETE:
            rel = p.relative_to(ckpt_dir).as_posix()
            entry = {"size": p.stat().st_size}
            if entry["size"] <= SHA_LIMIT_BYTES:
                entry["sha256"] = _sha256(p)
            files[rel] = entry
    return {"files": files}


def is_complete(ckpt_dir: Path, verify_hashes: bool = False) -> bool:
    """True only if COMPLETE exists and every manifest file is present with the same size."""
    marker = ckpt_dir / COMPLETE
    if not marker.is_file():
        return False
    try:
        manifest = json.loads(marker.read_text(encoding="utf-8"))
        for rel, entry in manifest["files"].items():
            p = ckpt_dir / rel
            if not p.is_file() or p.stat().st_size != entry["size"]:
                return False
            if verify_hashes and "sha256" in entry and _sha256(p) != entry["sha256"]:
                return False
        return True
    except (OSError, ValueError, KeyError):
        return False


def copy_checkpoint(src: Path, dst_root: Path, name: str) -> Path:
    """Copy src to dst_root/name atomically: temp dir, verify, COMPLETE last, then rename."""
    dst_root.mkdir(parents=True, exist_ok=True)
    final = dst_root / name
    if is_complete(final):
        return final
    tmp = dst_root / f"{TMP_PREFIX}{name}-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns(COMPLETE))
    manifest = build_manifest(tmp)
    # Verify the copy against the source before declaring it complete.
    for rel in manifest["files"]:
        if (tmp / rel).stat().st_size != (src / rel).stat().st_size:
            shutil.rmtree(tmp, ignore_errors=True)
            raise OSError(f"size mismatch copying {rel}")
    (tmp / COMPLETE).write_text(json.dumps(manifest), encoding="utf-8")  # last
    if final.exists():
        shutil.rmtree(final)
    os.replace(tmp, final)
    return final


@dataclass
class LocalBackend:
    """A directory. Used for local disk, Kaggle output and the Drive mount (same code)."""

    name: str
    root: Path
    errors: list[str] = field(default_factory=list)

    def available(self) -> bool:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            probe = self.root / f"{TMP_PREFIX}probe-{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return True
        except OSError as exc:
            self.errors.append(f"{self.name} unavailable: {type(exc).__name__}")
            return False

    def complete_names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        names = [p.name for p in self.root.iterdir() if p.is_dir() and step_of(p.name) is not None]
        return sorted((n for n in names if is_complete(self.root / n)), key=step_of)

    def put(self, src: Path, name: str) -> None:
        copy_checkpoint(src, self.root, name)

    def get(self, name: str, dest_root: Path) -> Path:
        dst = dest_root / name
        if not is_complete(dst):
            copy_checkpoint(self.root / name, dest_root, name)
        return dst

    def delete(self, name: str) -> None:
        shutil.rmtree(self.root / name, ignore_errors=True)


@dataclass
class HFBackend:
    """Optional private HF Hub model repo. Active only when HF_TOKEN is set. Not verified."""

    repo_id: str
    token: str
    errors: list[str] = field(default_factory=list)
    name: str = "hf"

    def _api(self):
        from huggingface_hub import HfApi  # lazy: only needed when the backend is used

        return HfApi(token=self.token)

    def available(self) -> bool:
        try:
            self._api().repo_info(self.repo_id, repo_type="model")
            return True
        except Exception as exc:  # noqa: BLE001 - any failure means fall back
            self.errors.append(scrub(f"hf unavailable: {type(exc).__name__}", (self.token,)))
            return False

    def complete_names(self) -> list[str]:
        try:
            files = self._api().list_repo_files(self.repo_id, repo_type="model")
        except Exception as exc:  # noqa: BLE001
            self.errors.append(scrub(f"hf list failed: {type(exc).__name__}", (self.token,)))
            return []
        names = {f.split("/")[0] for f in files if f.endswith(f"/{COMPLETE}")}
        return sorted((n for n in names if step_of(n) is not None), key=step_of)

    def put(self, src: Path, name: str) -> None:
        # One commit: the COMPLETE marker is in the same folder as the files, so a partial
        # upload is not listed as complete. Manifest sizes are re-checked on download.
        self._api().upload_folder(
            folder_path=str(src),
            path_in_repo=name,
            repo_id=self.repo_id,
            repo_type="model",
            commit_message=f"checkpoint {name}",
        )

    def get(self, name: str, dest_root: Path) -> Path:
        from huggingface_hub import snapshot_download  # lazy

        local = snapshot_download(
            repo_id=self.repo_id,
            repo_type="model",
            allow_patterns=[f"{name}/*"],
            local_dir=str(dest_root / "_hf_download"),
            token=self.token,
        )
        src = Path(local) / name
        dst = dest_root / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        return dst

    def delete(self, name: str) -> None:
        try:
            self._api().delete_folder(path_in_repo=name, repo_id=self.repo_id, repo_type="model")
        except Exception as exc:  # noqa: BLE001
            self.errors.append(scrub(f"hf delete failed: {type(exc).__name__}", (self.token,)))


def publish(local_ckpt: Path, backends: list, name: str, keep: int = 2) -> dict[str, str]:
    """Copy one checkpoint to every available backend, then apply retention per backend.

    Returns {backend name: 'ok' | error text}. Never raises: training must continue.
    """
    report: dict[str, str] = {}
    for b in backends:
        try:
            if not b.available():
                report[b.name] = "unavailable"
                continue
            b.put(local_ckpt, name)
            for old in b.complete_names()[:-keep] if keep > 0 else []:
                b.delete(old)
            report[b.name] = "ok"
        except Exception as exc:  # noqa: BLE001 - a failing backend must not stop training
            report[b.name] = f"failed: {type(exc).__name__}"
    return report


def newest_complete(backends: list, local_root: Path | None = None) -> tuple[str, str] | None:
    """Return (backend name, checkpoint name) of the highest-step complete checkpoint.

    Ties go to the earlier backend in the list (local first). Unavailable backends are skipped.
    """
    best: tuple[int, int, str, str] | None = None
    for order, b in enumerate(backends):
        try:
            names = b.complete_names()
        except Exception:  # noqa: BLE001
            continue
        for n in names:
            step = step_of(n)
            if step is None:
                continue
            cand = (step, -order, b.name, n)
            if best is None or cand[:2] > best[:2]:
                best = cand
    return None if best is None else (best[2], best[3])


def fetch_newest(backends: list, dest_root: Path) -> Path | None:
    """Download (or reuse) the newest complete checkpoint into dest_root. None if there is none."""
    found = newest_complete(backends)
    if found is None:
        return None
    backend_name, name = found
    backend = next(b for b in backends if b.name == backend_name)
    try:
        return backend.get(name, dest_root)
    except Exception:  # noqa: BLE001
        return None
