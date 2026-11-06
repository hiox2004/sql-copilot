import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from training.storage import (  # noqa: E402
    COMPLETE,
    LocalBackend,
    copy_checkpoint,
    fetch_newest,
    is_complete,
    newest_complete,
    publish,
    scrub,
    step_of,
)


def make_ckpt(root: Path, name: str, payload: bytes = b"adapter") -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "adapter_model.safetensors").write_bytes(payload)
    (d / "trainer_state.json").write_text('{"global_step": 1}', encoding="utf-8")
    return d


class FailingBackend:
    name = "drive"

    def available(self):
        raise OSError("mount gone")

    def complete_names(self):
        return []

    def put(self, src, name):
        raise OSError("I/O error")

    def delete(self, name):
        pass


def test_copy_is_complete_and_verified(tmp_path):
    src = make_ckpt(tmp_path / "local", "checkpoint-10")
    dst = copy_checkpoint(src, tmp_path / "durable", "checkpoint-10")
    assert is_complete(dst)
    assert (dst / COMPLETE).is_file()


def test_interrupted_copy_is_ignored(tmp_path):
    root = tmp_path / "durable"
    src = make_ckpt(tmp_path / "local", "checkpoint-20")
    # Simulate a crash mid-copy: files present, no COMPLETE marker, under the final name.
    half = root / "checkpoint-20"
    half.mkdir(parents=True)
    (half / "adapter_model.safetensors").write_bytes(b"partial")
    # And a leftover temp dir from an interrupted atomic copy.
    (root / ".tmp-checkpoint-20-999").mkdir()
    backend = LocalBackend("drive", root)
    assert backend.complete_names() == []
    assert newest_complete([backend]) is None
    # A later clean copy replaces the half-written one.
    copy_checkpoint(src, root, "checkpoint-20")
    assert backend.complete_names() == ["checkpoint-20"]


def test_truncated_file_after_complete_is_not_resumed(tmp_path):
    root = tmp_path / "durable"
    src = make_ckpt(tmp_path / "local", "checkpoint-30", payload=b"0123456789")
    dst = copy_checkpoint(src, root, "checkpoint-30")
    (dst / "adapter_model.safetensors").write_bytes(b"012")  # size no longer matches manifest
    assert not is_complete(dst)


def test_newest_complete_wins_across_backends(tmp_path):
    local = LocalBackend("local", tmp_path / "local")
    drive = LocalBackend("drive", tmp_path / "drive")
    make_ckpt(tmp_path / "local", "checkpoint-100")
    copy_checkpoint(tmp_path / "local" / "checkpoint-100", tmp_path / "local", "checkpoint-100")
    copy_checkpoint(tmp_path / "local" / "checkpoint-100", tmp_path / "drive", "checkpoint-100")
    src200 = make_ckpt(tmp_path / "src", "checkpoint-200")
    copy_checkpoint(src200, tmp_path / "drive", "checkpoint-200")
    assert newest_complete([local, drive]) == ("drive", "checkpoint-200")
    assert step_of("checkpoint-200") == 200 and step_of("best_adapter") is None


def test_failed_mount_falls_back_to_local(tmp_path):
    src = make_ckpt(tmp_path / "src", "checkpoint-40")
    local = LocalBackend("local", tmp_path / "local")
    report = publish(src, [FailingBackend(), local], "checkpoint-40")
    assert report["drive"].startswith("failed")
    assert report["local"] == "ok"
    assert newest_complete([FailingBackend(), local]) == ("local", "checkpoint-40")
    fetched = fetch_newest([FailingBackend(), local], tmp_path / "resume")
    assert fetched is not None and is_complete(fetched)


def test_retention_keeps_last_two(tmp_path):
    local = LocalBackend("local", tmp_path / "durable")
    for step in (10, 20, 30, 40):
        src = make_ckpt(tmp_path / "src", f"checkpoint-{step}")
        publish(src, [local], f"checkpoint-{step}", keep=2)
    assert local.complete_names() == ["checkpoint-30", "checkpoint-40"]


def test_scrub_removes_secret():
    assert "hf_secret" not in scrub("error with hf_secret inside", ("hf_secret",))
