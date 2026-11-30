"""Storage rules for the training run: keep-all retention, no silent old copy, loud fetch errors,
and refusal to resume a run whose config changed. Pure python, temp dirs and fakes only."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from training.storage import (  # noqa: E402
    CheckpointConflict,
    CheckpointFetchError,
    LocalBackend,
    RunConfigMismatch,
    check_run_config,
    copy_checkpoint,
    fetch_newest,
    has_checkpoint_dirs,
    publish,
)


def make_ckpt(root: Path, name: str, payload: bytes = b"adapter") -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "adapter_model.safetensors").write_bytes(payload)
    (d / "trainer_state.json").write_text('{"global_step": 1}', encoding="utf-8")
    return d


class ListFailsBackend:
    name = "drive"

    def complete_names(self):
        raise OSError("mount gone")

    def available(self):
        return True


class GetFailsBackend:
    name = "kaggle"

    def complete_names(self):
        return ["checkpoint-5"]

    def get(self, name, dest_root):
        raise OSError("read error")


def test_keep_zero_keeps_every_checkpoint(tmp_path):
    local = LocalBackend("local", tmp_path / "durable")
    for step in (25, 50, 75, 100, 125):
        src = make_ckpt(tmp_path / "src", f"checkpoint-{step}", payload=str(step).encode())
        report = publish(src, [local], f"checkpoint-{step}", keep=0)
        assert report == {"local": "ok"}
    assert local.complete_names() == [
        "checkpoint-25",
        "checkpoint-50",
        "checkpoint-75",
        "checkpoint-100",
        "checkpoint-125",
    ]


def test_keep_two_still_prunes_old_ones(tmp_path):
    local = LocalBackend("local", tmp_path / "durable")
    for step in (25, 50, 75):
        src = make_ckpt(tmp_path / "src", f"checkpoint-{step}")
        publish(src, [local], f"checkpoint-{step}", keep=2)
    assert local.complete_names() == ["checkpoint-50", "checkpoint-75"]


def test_identical_complete_copy_is_reused(tmp_path):
    src = make_ckpt(tmp_path / "src", "checkpoint-25")
    first = copy_checkpoint(src, tmp_path / "durable", "checkpoint-25")
    second = copy_checkpoint(src, tmp_path / "durable", "checkpoint-25")
    assert first == second


def test_differing_complete_copy_is_refused_not_kept(tmp_path):
    root = tmp_path / "durable"
    old = make_ckpt(tmp_path / "old", "checkpoint-25", payload=b"OLD-RUN")
    copy_checkpoint(old, root, "checkpoint-25")
    new = make_ckpt(tmp_path / "new", "checkpoint-25", payload=b"NEW-RUN")
    with pytest.raises(CheckpointConflict):
        copy_checkpoint(new, root, "checkpoint-25")
    # The old copy is untouched: it is neither replaced nor silently used for the new source.
    assert (root / "checkpoint-25" / "adapter_model.safetensors").read_bytes() == b"OLD-RUN"


def test_publish_reports_conflict_in_its_report(tmp_path):
    root = tmp_path / "durable"
    local = LocalBackend("local", root)
    copy_checkpoint(make_ckpt(tmp_path / "old", "checkpoint-25", b"OLD"), root, "checkpoint-25")
    src = make_ckpt(tmp_path / "new", "checkpoint-25", b"NEW")
    report = publish(src, [local], "checkpoint-25", keep=0)
    assert report["local"].startswith("failed: CheckpointConflict")


def test_fetch_reports_listing_errors_and_uses_other_backend(tmp_path):
    local = LocalBackend("local", tmp_path / "local")
    copy_checkpoint(make_ckpt(tmp_path / "src", "checkpoint-50"), local.root, "checkpoint-50")
    errors: list[str] = []
    got = fetch_newest([ListFailsBackend(), local], tmp_path / "resume", errors=errors)
    assert got is not None and got.name == "checkpoint-50"
    assert len(errors) == 1 and "drive: listing failed: OSError" in errors[0]


def test_fetch_raises_when_download_fails(tmp_path):
    with pytest.raises(CheckpointFetchError, match="kaggle"):
        fetch_newest([GetFailsBackend()], tmp_path / "resume")


def test_fetch_returns_none_only_when_nothing_is_listed(tmp_path):
    errors: list[str] = []
    empty = LocalBackend("local", tmp_path / "empty")
    assert fetch_newest([empty], tmp_path / "resume", errors=errors) is None
    assert errors == []


def test_has_checkpoint_dirs_sees_incomplete_steps(tmp_path):
    root = tmp_path / "durable"
    backend = LocalBackend("local", root)
    assert has_checkpoint_dirs([backend]) is False
    (root / "checkpoint-25").mkdir(parents=True)  # half-copied: no COMPLETE marker
    assert has_checkpoint_dirs([backend]) is True
    assert has_checkpoint_dirs([ListFailsBackend()]) is False  # no root, no crash


def test_run_config_is_written_then_accepted_when_same(tmp_path):
    run = tmp_path / "run"
    config = {"lr": 1e-4, "lora_dropout": 0.1, "data_sha256": {"train.jsonl": "ab"}}
    check_run_config(run, config)
    assert (run / "config.json").is_file()
    check_run_config(run, dict(config))  # same config: resume allowed


@pytest.mark.parametrize(
    "changed, key",
    [
        ({"lr": 2e-4}, "lr"),
        ({"lora_dropout": 0.05}, "lora_dropout"),
        ({"weight_decay": 0.0}, "weight_decay"),
        ({"data_sha256": {"train.jsonl": "cd"}}, "data_sha256"),
    ],
)
def test_resume_with_different_config_is_refused(tmp_path, changed, key):
    run = tmp_path / "run"
    base = {
        "lr": 1e-4,
        "lora_dropout": 0.1,
        "weight_decay": 0.01,
        "data_sha256": {"train.jsonl": "ab"},
    }
    check_run_config(run, base)
    with pytest.raises(RunConfigMismatch, match=key):
        check_run_config(run, {**base, **changed})
