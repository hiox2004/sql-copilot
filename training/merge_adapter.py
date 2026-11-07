"""Merge the best LoRA adapter into fp16 weights, in its OWN process, on the GPU.

Why separate: the merge used to run inside the training process on the CPU. That process already
holds a lot of RAM (datasets, the 4-bit model), and loading an 8 GB fp16 base next to it crashed
free Colab ("session crashed after using all available RAM"). Here a fresh process loads the base
straight onto the (now free) GPU, so RAM stays low.

Run it AFTER training finished and AFTER restarting the runtime (Runtime > Restart session):

    import os
    os.environ.update(RUN_ID="A1_qwen3-4b_lr0.0002_r16_e2", MODEL="qwen3-4b")
    %run /content/SQL_generator/training/merge_adapter.py

RUN_ID is the value the training cell printed on its first line ("run: ..."). UNTESTED on GPU.
"""

import os
import sys
from pathlib import Path

import yaml

REPO_DIR = Path(os.environ.get("REPO_DIR", "/content/SQL_generator"))
RUN_ID = os.environ.get("RUN_ID", "")
MODEL = os.environ.get("MODEL", "qwen3-4b")
DRIVE_ROOT = Path("/content/drive/MyDrive/sql_copilot")

if not RUN_ID:
    sys.exit("set RUN_ID first (the 'run: ...' value printed by the training cell)")

try:
    from google.colab import drive  # type: ignore

    drive.mount("/content/drive")
except ImportError:
    print("not Colab: DRIVE_ROOT must already point at the run's folder")

# Colab ships an old torchao that makes peft raise ImportError; we never use it.
os.system("pip -q uninstall -y torchao")

import torch  # noqa: E402
from peft import PeftModel  # noqa: E402
from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: E402

assert torch.cuda.is_available(), "no GPU: choose Runtime > Change runtime type > T4 GPU"
cfg = yaml.safe_load((REPO_DIR / "training" / "sweep.yaml").read_text(encoding="utf-8"))
base_name = cfg["models"][MODEL]["base"]
adapter = DRIVE_ROOT / "runs" / RUN_ID / "best_adapter"
assert adapter.exists(), f"no best adapter at {adapter}: did the training cell finish an eval?"

out = Path(f"/content/out/{RUN_ID}/merged-fp16")
out.mkdir(parents=True, exist_ok=True)
print("base:", base_name, "| adapter:", adapter)

# The whole fp16 model goes to GPU 0 (about 8 GB of the T4's 15 GB); host RAM stays low.
base = AutoModelForCausalLM.from_pretrained(base_name, dtype=torch.float16, device_map={"": 0})
merged = PeftModel.from_pretrained(base, str(adapter)).merge_and_unload()
merged.save_pretrained(str(out), safe_serialization=True)
AutoTokenizer.from_pretrained(base_name).save_pretrained(str(out))
print("merged fp16 model at", out)
print("GPU memory peak (GB):", round(torch.cuda.max_memory_allocated() / 1e9, 2))
print("Next: GGUF export (the shell cells in training/README.md).")
