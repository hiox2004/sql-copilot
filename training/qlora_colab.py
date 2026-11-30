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
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import yaml

# UNTESTED ON COLAB (plan 08 sections 3-4, built without a GPU). Changed here: KEEP (default 0 =
# keep every checkpoint), SAVE_EVERY default 25 with eval every SAVE_EVERY steps, LR default 1e-4,
# LORA_DROPOUT 0.1, WEIGHT_DECAY 0.01, SEED and NEFTUNE_ALPHA env, val_devlike eval set,
# metrics.jsonl with all eval losses, RUN_ID with dropout/decay/seed/data hash, and a config.json
# refusal on resume.

# Less GPU memory wasted between allocations (the T4 ran near full in the smoke test).
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
MODEL = os.environ.get("MODEL", "qwen3-4b")  # or "qwen2.5-coder-1.5b"
SMOKE = os.environ.get("SMOKE", "0") == "1"  # True: 50 rows, 20 steps, prints peak memory
REPO_URL = "https://github.com/YOUR_USER/SQL_generator.git"
REPO_DIR = Path("/content/SQL_generator")  # Kaggle: /kaggle/working/SQL_generator
# DATA_DIR: folder with train.jsonl, val.jsonl, val_devlike.jsonl (and val_paraphrase.jsonl).
# data/training is gitignored, so a git clone has none: unzip colab_bundle_<ARM>.zip
# and point DATA_DIR at its data/training folder, e.g. /content/bundle/data/training.
DATA_DIR = Path(os.environ.get("DATA_DIR", str(REPO_DIR / "data" / "training")))
ARM = os.environ.get("ARM", "adhoc")  # arm name from data/training/arms/ (A1..A4, B1..)
DRIVE_ROOT = Path("/content/drive/MyDrive/sql_copilot")  # Colab Drive mount (see Cell 2b)
SEED = int(os.environ.get("SEED", "42"))
# Hyperparameters: plan 08 section 4. Defaults are the R1 settings; override with env vars.
LR = float(os.environ.get("LR", "1e-4"))
R = int(os.environ.get("R", "16"))
EPOCHS = int(os.environ.get("EPOCHS", "2"))
NEFTUNE_ALPHA = float(os.environ.get("NEFTUNE_ALPHA") or 0) or None  # None = off (default)
SAVE_EVERY = int(os.environ.get("SAVE_EVERY", "25"))  # steps between checkpoints AND evals
KEEP = int(os.environ.get("KEEP", "0"))  # checkpoints kept per backend; 0 = keep all

CFG = (
    yaml.safe_load((REPO_DIR / "training" / "sweep.yaml").read_text(encoding="utf-8"))
    if (REPO_DIR / "training" / "sweep.yaml").exists()
    else None
)
assert CFG is not None, "clone the repo first (Cell 2 runs before this file is readable)"
M = CFG["models"][MODEL]
S = CFG["shared"]
LORA_DROPOUT = float(os.environ.get("LORA_DROPOUT", S["lora_dropout"]))  # sweep.yaml: 0.1
WEIGHT_DECAY = float(os.environ.get("WEIGHT_DECAY", S["weight_decay"]))  # sweep.yaml: 0.01
BEST_METRIC = "eval_val_loss"  # the ONLY loss used to pick best_adapter; stored in best.json


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Data identity: full SHA-256 of each file the run reads. The first 8 hex of train.jsonl go into
# RUN_ID; all of them go into config.json, so a rebuilt dataset cannot resume the old run.
DATA_SHA = {}
for _name in ("train.jsonl", "val.jsonl", "val_devlike.jsonl"):
    assert (DATA_DIR / _name).exists(), f"missing {DATA_DIR / _name}: run make_colab_bundle first"
    DATA_SHA[_name] = file_sha256(DATA_DIR / _name)
DATA_HASH8 = DATA_SHA["train.jsonl"][:8]
NF = f"_nf{NEFTUNE_ALPHA:g}" if NEFTUNE_ALPHA else ""
RUN_ID = (
    f"{ARM}_{MODEL}_lr{LR:g}_r{R}_e{EPOCHS}_do{LORA_DROPOUT:g}_wd{WEIGHT_DECAY:g}"
    f"_s{SEED}{NF}_d{DATA_HASH8}" + ("_smoke" if SMOKE else "")
)
CONFIG = {  # everything that shapes the run; written to RUN_DIR/config.json (see storage)
    "arm": ARM,
    "model": MODEL,
    "base": M["base"],
    "smoke": SMOKE,
    "lr": LR,
    "r": R,
    "epochs": EPOCHS,
    "lora_alpha_factor": S["lora_alpha_factor"],
    "lora_dropout": LORA_DROPOUT,
    "weight_decay": WEIGHT_DECAY,
    "neftune_alpha": NEFTUNE_ALPHA,
    "seed": SEED,
    "save_every": SAVE_EVERY,
    "target_modules": S["target_modules"],
    "lr_scheduler": S["lr_scheduler"],
    "warmup_ratio": S["warmup_ratio"],
    "max_seq_len": S["max_seq_len"],
    "per_device_batch": M["per_device_batch"],
    "grad_accum": M["grad_accum"],
    "data_sha256": DATA_SHA,
}
RUN_DIR = DRIVE_ROOT / "runs" / RUN_ID  # small durable state (adapter, logs)
LOCAL_DIR = Path(f"/content/out/{RUN_ID}")  # merged + GGUF (big, not on Drive)
CKPT_LOCAL = LOCAL_DIR / "checkpoints"  # every checkpoint is written here first
BEST_ADAPTER = RUN_DIR / "best_adapter"
TRAINER_STATE = RUN_DIR / "trainer_state.json"
METRICS_LOG = RUN_DIR / "metrics.jsonl"  # one row per eval step: all eval losses (on Drive)
print("run:", RUN_ID, "base:", M["base"], "smoke:", SMOKE)

# %% Cell 2: clone the repo (skip if already uploaded to /content).
if not REPO_DIR.exists():
    os.system(f"git clone --depth 1 {REPO_URL} {REPO_DIR}")
sys.path.insert(0, str(REPO_DIR))  # data files were asserted in the settings cell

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
from training.storage import (  # noqa: E402
    HFBackend,
    LocalBackend,
    check_run_config,
    fetch_newest,
    has_checkpoint_dirs,
    publish,
)

# Refuses a resume whose config.json differs from this run (UNTESTED on Colab).
check_run_config(RUN_DIR, CONFIG)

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
# Dev golden items in training-row format (training/data_gen/devlike_val.py). Logged every eval;
# NEVER used to pick the adapter. Dev only: test items are never built into this file.
devlike_rows = load_rows(DATA_DIR / "val_devlike.jsonl", S["smoke"]["eval_rows"] if SMOKE else None)
devlike_ds = encode_all(devlike_rows, "val_devlike")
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
    "val_devlike:",
    len(devlike_ds),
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
        lora_dropout=LORA_DROPOUT,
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
    weight_decay=WEIGHT_DECAY,
    fp16=True,  # T4: fp16 only. On Ampere+ (A100/L4) set bf16=True instead.
    # Every SAVE_EVERY steps: all eval sets (val, val_paraphrase, val_devlike), then a checkpoint.
    # SMOKE: every 10 steps, so eval, best adapter and checkpoint publishing run in 20 steps.
    eval_strategy="steps",
    eval_steps=10 if SMOKE else SAVE_EVERY,
    save_strategy="steps",  # checkpoint every SAVE_EVERY steps (local), published by callback
    save_steps=10 if SMOKE else SAVE_EVERY,
    save_total_limit=None,  # retention is handled by training/storage.publish (KEEP, 0 = all)
    load_best_model_at_end=False,  # incompatible with mid-epoch saves; best kept by callback
    logging_steps=10,
    gradient_checkpointing=M["gradient_checkpointing"],
    seed=SEED,
    # UNTESTED: NEFTune noise (off unless NEFTUNE_ALPHA is set); check kwarg on transformers 5.
    neftune_noise_alpha=NEFTUNE_ALPHA,
    report_to="none",
    remove_unused_columns=False,
    **smoke_kwargs,
)
from transformers import TrainerCallback  # noqa: E402


class DurableCheckpoints(TrainerCallback):
    """After each save: copy the checkpoint to every durable backend. After each full set of eval
    sets for one step: append all losses to METRICS_LOG, and keep the best adapter by BEST_METRIC
    (eval_val_loss only). best.json records its metric name, so a changed metric never resumes a
    stale best. Errors are printed (no tokens) and training goes on."""

    def __init__(self, expected_keys):
        self.expected = set(expected_keys)  # one eval_<set>_loss per eval set
        self.best = self._load_best()
        self.pending: dict = {}  # losses of the current step (one on_evaluate call per set)
        self.pending_step = None

    @staticmethod
    def _load_best() -> float:
        """Resume-safe: the best loss survives a disconnect (stored on Drive in best.json).
        A best.json written under another metric is ignored, so the adapter is re-picked."""
        try:
            data = json.loads((RUN_DIR / "best.json").read_text(encoding="utf-8"))
            if data.get("metric") != BEST_METRIC:
                print(f"best.json metric {data.get('metric')!r} != {BEST_METRIC!r}: ignored")
                return float("inf")
            return float(data["eval_loss"])
        except (OSError, ValueError, KeyError, TypeError):
            return float("inf")

    def on_save(self, args, state, control, **kwargs):
        name = f"checkpoint-{state.global_step}"
        src = Path(args.output_dir) / name
        report = publish(src, BACKENDS, name, keep=KEEP)
        print(name, report)

    def on_evaluate(self, args, state, control, metrics=None, model=None, **kwargs):
        m = {k: v for k, v in (metrics or {}).items() if k in self.expected}
        if not m:
            return
        step = state.global_step
        if step != self.pending_step:
            self.pending, self.pending_step = {}, step
        self.pending.update(m)
        if not self.expected <= self.pending.keys():
            return  # wait for the other eval sets of this step
        losses = {k: float(self.pending[k]) for k in sorted(self.expected)}
        self.pending = {}
        row = {"step": step, "epoch": state.epoch, **losses}
        with METRICS_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        print("eval", step, {k.replace("eval_", ""): round(v, 4) for k, v in losses.items()})
        loss = losses[BEST_METRIC]  # the ONLY number used to pick best_adapter
        if loss < self.best:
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
                json.dumps(
                    {
                        "metric": BEST_METRIC,
                        "eval_loss": loss,
                        "step": step,
                        "epoch": state.epoch,
                        "losses": losses,  # all eval losses at the same step
                    }
                ),
                encoding="utf-8",
            )
            os.replace(best_tmp, RUN_DIR / "best.json")
            self.best = loss
            print(f"new best {BEST_METRIC} {loss:.4f} at step {step}: saved best adapter")


# Dict of eval sets: the Trainer logs eval_<name>_loss per set, one on_evaluate call each.
eval_sets = {
    "val": val_ds,
    "val_devlike": devlike_ds,
    **({"val_paraphrase": para_ds} if para_ds is not None else {}),
}
trainer = Trainer(
    model=model,
    args=args,
    train_dataset=train_ds,
    eval_dataset=eval_sets,
    data_collator=collate,
    callbacks=[DurableCheckpoints({f"eval_{name}_loss" for name in eval_sets})],
)

# %% Cell 6: train. Re-run this cell after a disconnect: it resumes from the last Drive checkpoint.
# Resume from the newest COMPLETE checkpoint on any backend (local, then Drive/Kaggle/HF).
# Half-copied checkpoints (no COMPLETE marker) are ignored. None means a fresh start.
fetch_errors: list[str] = []
resume_dir = fetch_newest(BACKENDS, CKPT_LOCAL.parent / "resume", errors=fetch_errors)
for err in fetch_errors:
    print("STORAGE WARNING:", err)
if resume_dir is None and (fetch_errors or has_checkpoint_dirs(BACKENDS)):
    # Steps exist (or a backend failed) but nothing is resumable: a scratch start would overwrite
    # or shadow the run. Stop and look at the printed errors instead.
    raise RuntimeError("checkpoints exist but none is resumable; not starting from scratch")
print("resuming from", resume_dir if resume_dir else "scratch")
trainer.train(resume_from_checkpoint=str(resume_dir) if resume_dir else None)
if SMOKE:
    print("SMOKE peak GPU memory (GB):", round(torch.cuda.max_memory_allocated() / 1e9, 2))
    print("SMOKE ok if loss decreased and no OOM. Then run the full config (SMOKE=0).")

# %% Cell 7: print per-epoch val loss and save the best adapter + trainer state to Drive.
if METRICS_LOG.exists():  # one row per eval step: val, val_devlike, val_paraphrase (if present)
    print(METRICS_LOG.read_text(encoding="utf-8"))
tokenizer.save_pretrained(str(BEST_ADAPTER))
trainer.state.save_to_json(str(TRAINER_STATE))
print("best adapter at", BEST_ADAPTER, "(kept by DurableCheckpoints.on_evaluate)")

# %% Cell 8: merge is a SEPARATE step now (training/merge_adapter.py).
# The in-process merge crashed free Colab (RAM). After training: Runtime > Restart session, then run
#   os.environ.update(RUN_ID="<the run: value printed above>", MODEL="qwen3-4b")
#   %run /content/SQL_generator/training/merge_adapter.py
print("training done. best adapter on Drive:", BEST_ADAPTER)
print("next: Runtime > Restart session, then run training/merge_adapter.py with RUN_ID =", RUN_ID)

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
