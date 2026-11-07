# %% [markdown]
# # SQL Copilot: QLoRA fine-tune (Colab T4 / Kaggle), config from training/sweep.yaml
#
# UNTESTED ON GPU: written on a machine with no GPU. Run the SMOKE cell first, then the full run.
#
# Models: `qwen3-4b` (primary, Qwen/Qwen3-4B-Instruct-2507) or `qwen2.5-coder-1.5b` (fallback).
# Set MODEL below. Hyperparameters come from training/sweep.yaml (LR, R, EPOCHS env overrides).
#
# Flow: smoke test -> train with per-epoch val loss -> best adapter + trainer state to Drive
#       (resumable) -> merge fp16 -> GGUF Q8_0 and Q4_K_M -> print the local eval command.
#
# Data: data/training/train.jsonl and val.jsonl (chat messages; the last assistant turn is the
# target, loss only on it, see training/masking.py). Upload data/training to Drive first, or use
# the bundle from scripts/make_colab_bundle.py.

# %% [markdown]
# ## Cell 1: install (run once per runtime). Pins are a best guess; see training/README.md.
# ```
# !pip -q install "transformers>=5.0" "peft>=0.19.1" "accelerate>=1.4.0" \
#     "bitsandbytes>=0.45"  # verify: current stable bitsandbytes not confirmed by web search \
#     datasets pyyaml
# ```
# trl is NOT used: the loop is a plain transformers Trainer, so no trl SFT API to break.

# %% Settings. Edit MODEL / paths; LR, R, EPOCHS, SMOKE can also come from the environment.
import json
import os
import shutil
import sys
from pathlib import Path

import yaml

MODEL = os.environ.get("MODEL", "qwen3-4b")  # or "qwen2.5-coder-1.5b"
SMOKE = os.environ.get("SMOKE", "0") == "1"  # True: 50 rows, 20 steps, prints peak memory
REPO_URL = "https://github.com/YOUR_USER/SQL_generator.git"
REPO_DIR = Path("/content/SQL_generator")  # Kaggle: /kaggle/working/SQL_generator
# DATA_DIR: folder with train.jsonl, val.jsonl (and val_paraphrase.jsonl). data/training is
# gitignored, so a git clone has none: unzip colab_bundle_<ARM>.zip and point DATA_DIR at its
# data/training folder, e.g. DATA_DIR=/content/bundle/data/training.
DATA_DIR = Path(os.environ.get("DATA_DIR", str(REPO_DIR / "data" / "training")))
ARM = os.environ.get("ARM", "adhoc")  # arm name from data/training/arms/ (A1..A4)
DRIVE_ROOT = Path("/content/drive/MyDrive/sql_copilot")  # Colab Drive mount (see Cell 2b)
SEED = 42

CFG = (
    yaml.safe_load((REPO_DIR / "training" / "sweep.yaml").read_text(encoding="utf-8"))
    if (REPO_DIR / "training" / "sweep.yaml").exists()
    else None
)
assert CFG is not None, "clone the repo first (Cell 2 runs before this file is readable)"
M = CFG["models"][MODEL]
S = CFG["shared"]
LR = float(os.environ.get("LR", "2e-4"))
R = int(os.environ.get("R", "16"))
EPOCHS = int(os.environ.get("EPOCHS", "2"))
RUN_ID = f"{ARM}_{MODEL}_lr{LR:g}_r{R}_e{EPOCHS}" + ("_smoke" if SMOKE else "")
RUN_DIR = DRIVE_ROOT / "runs" / RUN_ID  # small durable state (adapter, logs)
LOCAL_DIR = Path(f"/content/out/{RUN_ID}")  # merged + GGUF (big, not on Drive)
CKPT_LOCAL = LOCAL_DIR / "checkpoints"  # every checkpoint is written here first
SAVE_EVERY = int(os.environ.get("SAVE_EVERY", "50"))  # optimizer steps between checkpoints
BEST_ADAPTER = RUN_DIR / "best_adapter"
TRAINER_STATE = RUN_DIR / "trainer_state.json"
print("run:", RUN_ID, "base:", M["base"], "smoke:", SMOKE)

# %% Cell 2: clone the repo (skip if already uploaded to /content).
if not REPO_DIR.exists():
    os.system(f"git clone --depth 1 {REPO_URL} {REPO_DIR}")
for name in ("train.jsonl", "val.jsonl"):
    assert (DATA_DIR / name).exists(), f"missing {DATA_DIR / name}: run make_colab_bundle first"
sys.path.insert(0, str(REPO_DIR))

# %% Cell 2b: Drive mount (Colab only). Resumable state goes to Drive so a disconnect is cheap.
try:
    from google.colab import drive  # type: ignore

    drive.mount("/content/drive")
except ImportError:
    print("not Colab: DRIVE_ROOT must be a writable path")
RUN_DIR.mkdir(parents=True, exist_ok=True)

# %% Cell 2c: durable checkpoint backends (training/storage.py). A failing backend is skipped,
# never fatal. HF is used only if HF_TOKEN is set (private repo, name in HF_REPO). The token is
# read from the environment and never printed.
sys.path.insert(0, str(REPO_DIR / "training"))  # storage.py is also importable as training.storage
from training.storage import HFBackend, LocalBackend  # noqa: E402

# Roots are per RUN_ID: checkpoint-N names repeat across runs, so a smoke checkpoint must never
# be resumed by a full run.
BACKENDS = [LocalBackend("local", CKPT_LOCAL.parent / "durable_local")]
if Path("/content/drive/MyDrive").exists():  # Drive mounted (Colab)
    BACKENDS.append(LocalBackend("drive", DRIVE_ROOT / "ckpts" / RUN_ID))
if Path("/kaggle/working").exists():  # Kaggle output
    BACKENDS.append(LocalBackend("kaggle", Path("/kaggle/working/ckpts") / RUN_ID))
if os.environ.get("HF_TOKEN"):
    BACKENDS.append(
        HFBackend(os.environ.get("HF_REPO", "your-user/sql-copilot-ckpts"), os.environ["HF_TOKEN"])
    )
print("checkpoint backends:", [b.name for b in BACKENDS])  # names only, never tokens

# %% Cell 3: dataset. Masking is ours (training/masking.py), so it does not depend on trainer.
import torch  # noqa: E402
from datasets import Dataset  # noqa: E402
from training.masking import encode_example, encode_within_limit  # noqa: E402
from transformers import AutoTokenizer  # noqa: E402

tokenizer = AutoTokenizer.from_pretrained(M["base"])
if tokenizer.pad_token is None:
    tokenizer.pad_token = tokenizer.eos_token


def load_rows(path: Path, limit: int | None = None) -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    return rows[:limit] if limit else rows


def encode_all(rows: list[dict], name: str) -> Dataset:
    """Rows longer than max_seq_len are DROPPED, never truncated (truncation removes the answer)."""
    kept, dropped, longest = encode_within_limit(
        tokenizer, [r["messages"] for r in rows], S["max_seq_len"]
    )
    print(
        f"{name}: kept {len(kept)}, dropped {len(dropped)} over {S['max_seq_len']} tokens;"
        f" first 3 as (row, tokens): {dropped[:3]}"
    )
    if SMOKE:
        print(f"{name}: longest tokenized example = {longest} tokens")
    assert kept, f"{name}: every row is over the length limit"
    return Dataset.from_list(kept)


train_rows = load_rows(DATA_DIR / "train.jsonl", S["smoke"]["rows"] if SMOKE else None)
val_rows = load_rows(DATA_DIR / "val.jsonl", S["smoke"]["eval_rows"] if SMOKE else None)
train_ds = encode_all(train_rows, "train").shuffle(seed=SEED)
val_ds = encode_all(val_rows, "val")
# Paraphrased questions for the phrasing-memorisation check. Logged separately; NEVER used to
# pick the best adapter (that uses val.jsonl only).
PARA_FILE = DATA_DIR / "val_paraphrase.jsonl"
para_rows = (
    load_rows(PARA_FILE, S["smoke"]["eval_rows"] if SMOKE else None) if PARA_FILE.exists() else []
)
if SMOKE:
    assert para_rows, "SMOKE must exercise the val_paraphrase path: file missing"
para_ds = encode_all(para_rows, "val_paraphrase") if para_rows else None
print(
    "train:",
    len(train_ds),
    "val:",
    len(val_ds),
    "val_paraphrase:",
    len(para_ds) if para_ds is not None else "absent",
)

# (6) Chat-template and mask-boundary check before training. Both target models
# (Qwen/Qwen3-4B-Instruct-2507 and Qwen/Qwen2.5-Coder-1.5B-Instruct) use ChatML. Expected: the
# generation prompt holds system/user/assistant turns, and the trained tokens are exactly the
# final assistant answer plus <|im_end|>. UNTESTED on a GPU runtime: check the printout by eye.
_prompt = tokenizer.apply_chat_template(
    train_rows[0]["messages"][:-1], tokenize=False, add_generation_prompt=True
)
for _tag in ("<|im_start|>system", "<|im_start|>user", "<|im_start|>assistant"):
    assert _tag in _prompt, f"chat template for {M['base']} lacks {_tag}"
_ex = encode_example(tokenizer, train_rows[0]["messages"], None)
_trained = tokenizer.decode(
    [t for t, lab in zip(_ex["input_ids"], _ex["labels"], strict=True) if lab != -100]
)
print("TRAINED TEXT (should be the assistant JSON then <|im_end|>):", repr(_trained[:200]))
assert _trained.rstrip().endswith("<|im_end|>"), "mask boundary wrong: answer must end the target"

# %% Cell 4: load the base model in 4-bit NF4 (double quant), fp16 compute for T4.
from transformers import AutoModelForCausalLM, BitsAndBytesConfig  # noqa: E402

assert torch.cuda.is_available(), "no GPU: set Runtime > T4 GPU (or Kaggle GPU)"
bnb = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type=S["quant_type"],
    bnb_4bit_compute_dtype=torch.float16,
    bnb_4bit_use_double_quant=S["double_quant"],
)
model = AutoModelForCausalLM.from_pretrained(
    M["base"], quantization_config=bnb, device_map={"": 0}, dtype=torch.float16
)
model.config.use_cache = False

# %% Cell 5: LoRA + trainer. Per-epoch val loss; best checkpoint kept; resumable on Drive.
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training  # noqa: E402
from transformers import Trainer, TrainingArguments  # noqa: E402


def collate(batch):
    """Right-pad input_ids with pad, labels with -100, attention_mask with 0."""
    width = max(len(b["input_ids"]) for b in batch)

    def padded(key, fill):
        return torch.tensor([b[key] + [fill] * (width - len(b[key])) for b in batch])

    return {
        "input_ids": padded("input_ids", tokenizer.pad_token_id),
        "labels": padded("labels", -100),
        "attention_mask": padded("attention_mask", 0),
    }


model = prepare_model_for_kbit_training(
    model, use_gradient_checkpointing=M["gradient_checkpointing"]
)
model = get_peft_model(
    model,
    LoraConfig(
        r=R,
        lora_alpha=S["lora_alpha_factor"] * R,
        lora_dropout=S["lora_dropout"],
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=S["target_modules"],
    ),
)
model.print_trainable_parameters()

smoke_kwargs = {"max_steps": S["smoke"]["max_steps"]} if SMOKE else {}
args = TrainingArguments(
    output_dir=str(CKPT_LOCAL),
    num_train_epochs=EPOCHS,
    per_device_train_batch_size=M["per_device_batch"],
    per_device_eval_batch_size=M["per_device_batch"],
    gradient_accumulation_steps=M["grad_accum"],
    learning_rate=LR,
    lr_scheduler_type=S["lr_scheduler"],
    # transformers 5.x removed warmup_ratio: a float in [0, 1) for warmup_steps is a ratio of steps.
    warmup_steps=S["warmup_ratio"],
    weight_decay=S["weight_decay"],
    fp16=True,  # T4: fp16 only. On Ampere+ (A100/L4) set bf16=True instead.
    # Full runs: val loss once per epoch. SMOKE: every 10 steps, so eval, best adapter and
    # checkpoint publishing all run inside the 20-step smoke test.
    eval_strategy="steps" if SMOKE else "epoch",
    eval_steps=10 if SMOKE else None,
    save_strategy="steps",  # checkpoint every SAVE_EVERY steps (local), published by callback
    save_steps=10 if SMOKE else SAVE_EVERY,
    save_total_limit=None,  # retention is handled by training/storage.publish (keep last 2)
    load_best_model_at_end=False,  # incompatible with mid-epoch saves; best kept by callback
    logging_steps=10,
    gradient_checkpointing=M["gradient_checkpointing"],
    seed=SEED,
    report_to="none",
    remove_unused_columns=False,
    **smoke_kwargs,
)
from training.storage import fetch_newest, publish  # noqa: E402
from transformers import TrainerCallback  # noqa: E402


class DurableCheckpoints(TrainerCallback):
    """After each save: copy the checkpoint to every durable backend. After each eval: keep the
    best adapter (lowest val loss) on Drive. Errors are printed (no tokens) and training goes on."""

    def __init__(self):
        self.best = self._load_best()
        self.seen: dict = {}  # latest metrics from every eval set (one on_evaluate call per set)

    @staticmethod
    def _load_best() -> float:
        """Resume-safe: the best loss survives a disconnect (stored on Drive in best.json)."""
        try:
            data = json.loads((RUN_DIR / "best.json").read_text(encoding="utf-8"))
            return float(data["eval_loss"])
        except (OSError, ValueError, KeyError):
            return float("inf")

    def on_save(self, args, state, control, **kwargs):
        name = f"checkpoint-{state.global_step}"
        src = Path(args.output_dir) / name
        report = publish(src, BACKENDS, name, keep=2)
        print(name, report)

    def on_evaluate(self, args, state, control, metrics=None, model=None, **kwargs):
        m = metrics or {}
        self.seen.update(m)
        if "eval_val_paraphrase_loss" in m and "eval_val_loss" in self.seen:
            v, para = self.seen["eval_val_loss"], m["eval_val_paraphrase_loss"]
            print(f"eval_val {v:.4f}  eval_val_paraphrase {para:.4f}  gap {para - v:+.4f}")
        loss = m.get("eval_val_loss")  # the ONLY number used to pick best_adapter
        if loss is None:
            return  # this call carried only the paraphrase metrics
        if loss is not None and loss < self.best:
            # Atomic: write a temp dir, then rename it over the old adapter.
            tmp = BEST_ADAPTER.with_name(BEST_ADAPTER.name + ".tmp")
            if tmp.exists():
                shutil.rmtree(tmp)
            model.save_pretrained(str(tmp))
            if BEST_ADAPTER.exists():
                shutil.rmtree(BEST_ADAPTER)
            os.replace(tmp, BEST_ADAPTER)
            best_tmp = RUN_DIR / "best.json.tmp"
            best_tmp.write_text(
                json.dumps({"eval_loss": loss, "epoch": state.epoch}), encoding="utf-8"
            )
            os.replace(best_tmp, RUN_DIR / "best.json")
            self.best = loss
            print(f"new best val loss {loss:.4f} at epoch {state.epoch}: saved best adapter")


# Dict of eval sets: Trainer logs eval_val_loss and eval_val_paraphrase_loss separately.
eval_sets = {"val": val_ds, **({"val_paraphrase": para_ds} if para_ds is not None else {})}
trainer = Trainer(
    model=model,
    args=args,
    train_dataset=train_ds,
    eval_dataset=eval_sets,
    data_collator=collate,
    callbacks=[DurableCheckpoints()],
)

# %% Cell 6: train. Re-run this cell after a disconnect: it resumes from the last Drive checkpoint.
# Resume from the newest COMPLETE checkpoint on any backend (local, then Drive/Kaggle/HF).
# Half-copied checkpoints (no COMPLETE marker) are ignored. None means a fresh start.
resume_dir = fetch_newest(BACKENDS, CKPT_LOCAL.parent / "resume")
print("resuming from", resume_dir if resume_dir else "scratch")
trainer.train(resume_from_checkpoint=str(resume_dir) if resume_dir else None)
if SMOKE:
    print("SMOKE peak GPU memory (GB):", round(torch.cuda.max_memory_allocated() / 1e9, 2))
    print("SMOKE ok if loss decreased and no OOM. Then run the full config (SMOKE=0).")

# %% Cell 7: print per-epoch val loss and save the best adapter + trainer state to Drive.
history = [h for h in trainer.state.log_history if "eval_val_loss" in h]
for h in history:
    line = f"epoch {h.get('epoch')}: val loss {h['eval_val_loss']:.4f}"
    if "eval_val_paraphrase_loss" in h:
        gap = h["eval_val_paraphrase_loss"] - h["eval_val_loss"]
        line += f"  paraphrase {h['eval_val_paraphrase_loss']:.4f}  gap {gap:+.4f}"
    print(line)
tokenizer.save_pretrained(str(BEST_ADAPTER))
trainer.state.save_to_json(str(TRAINER_STATE))
print("best adapter at", BEST_ADAPTER, "(kept by DurableCheckpoints.on_evaluate)")

# %% Cell 8: merge the best adapter into fp16 weights. Done on CPU from a fresh fp16 base.
# RAM: about 9 GB for a 4B model (Colab high-RAM runtimes are enough). Output stays local
# (about 8 GB, too big for Drive quota).
os.system("pip -q uninstall -y torchao")  # Colab's old torchao makes peft raise ImportError
from peft import PeftModel  # noqa: E402

del trainer, model
torch.cuda.empty_cache()
base = AutoModelForCausalLM.from_pretrained(M["base"], dtype=torch.float16, device_map="cpu")
# BEST_ADAPTER holds the best epoch by val loss, not the last step.
merged = PeftModel.from_pretrained(base, str(BEST_ADAPTER)).merge_and_unload()
MERGED_DIR = LOCAL_DIR / "merged-fp16"
MERGED_DIR.mkdir(parents=True, exist_ok=True)
merged.save_pretrained(str(MERGED_DIR), safe_serialization=True)
tokenizer.save_pretrained(str(MERGED_DIR))
print("merged fp16 model at", MERGED_DIR)

# %% [markdown]
# ## Cell 9+: GGUF export (SHELL commands, not Python; run each in its own Colab cell)
# Two quantisations: Q8_0 (closest to fp16) and Q4_K_M (the format the laptop serves).
# Score the quantised file you serve; compare Q8_0 vs Q4_K_M to see quantisation drift.
#
# ```
# !git clone --branch b12175 --depth 1 https://github.com/ggml-org/llama.cpp /content/llama.cpp
# # b12175 = LLAMA_TAG in scripts/setup_llama.sh (the engine the laptop serves). Keep equal.
# !pip -q install -r /content/llama.cpp/requirements/requirements-convert_hf_to_gguf.txt
# !python /content/llama.cpp/convert_hf_to_gguf.py /content/out/<RUN_ID>/merged-fp16 \
#      --outtype f16 --outfile /content/out/<RUN_ID>/model-f16.gguf
# !cmake -S /content/llama.cpp -B /content/llama.cpp/build && \
#      cmake --build /content/llama.cpp/build --config Release --target llama-quantize -j
# # Q8_0 and Q4_K_M from the f16 file:
# !/content/llama.cpp/build/bin/llama-quantize /content/out/<RUN_ID>/model-f16.gguf \
#      /content/out/<RUN_ID>/model-Q8_0.gguf Q8_0
# !/content/llama.cpp/build/bin/llama-quantize /content/out/<RUN_ID>/model-f16.gguf \
#      /content/out/<RUN_ID>/model-Q4_K_M.gguf Q4_K_M
# # OPTIONAL imatrix (better Q4 quality, needs a calibration text file; not done by default):
# # !/content/llama.cpp/build/bin/llama-imatrix -m .../model-f16.gguf -f calib.txt -o imatrix.dat
# # !/content/llama.cpp/build/bin/llama-quantize --imatrix imatrix.dat model-f16.gguf \
# #      model-Q4_K_M.gguf Q4_K_M
# ```
# Replace <RUN_ID> with the value printed in Cell 1. Download the two GGUFs and the best_adapter
# folder from Drive to your PC. Do NOT commit them to git. Put GGUFs in models/ (gitignored).

# %% Cell 10 (run last): print the exact local evaluation command. Paths are the GGUFs above.
LABEL_Q4 = f"{RUN_ID}-q4km"
LABEL_Q8 = f"{RUN_ID}-q8"
GGUF_Q4 = f"models/{RUN_ID}/model-Q4_K_M.gguf"
GGUF_Q8 = f"models/{RUN_ID}/model-Q8_0.gguf"
print("Run on your PC (repo root), one GGUF at a time (one llama-server at a time).")
print("Serve first: MODEL=<gguf> bash scripts/start_llama.sh, then:")
print(f'  python scripts/run_model_matrix.py --model "{LABEL_Q4}={GGUF_Q4}" --only "{LABEL_Q4}"')
print(f'  python scripts/run_model_matrix.py --model "{LABEL_Q8}={GGUF_Q8}" --only "{LABEL_Q8}"')
print("UNTESTED: flags read from scripts/run_model_matrix.py argparse.")
