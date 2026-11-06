# %% [markdown]
# # SQL Copilot: QLoRA fine-tune of Qwen3-4B-Instruct-2507 (Colab / Kaggle)
#
# UNTESTED: written on a machine without a GPU. Run it once on a GPU runtime and fix what breaks.
#
# What it does:
#   1. Clones the repo (it holds data/training/train.jsonl). Each row is a ready chat example
#      (system, user, assistant) built by the repo's prompt builder, so nothing is rebuilt here.
#   2. Loads the base model in 4-bit (bitsandbytes NF4) and adds a LoRA adapter (r=16).
#   3. Trains 2 epochs with transformers Trainer + peft. Loss on the answer only
#      (labels masked in training/masking.py).
#   4. Saves the LoRA adapter, merges it into 16-bit weights, and prints the GGUF export steps.
#
# Heavy deps (torch, transformers, trl, peft, bitsandbytes) are NOT in pyproject.toml on purpose.
# Install them only in the Colab/Kaggle runtime (see the install cell).

# %% [markdown]
# ## Cell 1: install (run once per runtime)
# Pins are versions current when this was written. Untested; if an import fails, use the
# versions your runtime already has.
# ```
# !pip -q install "transformers>=4.51" "peft>=0.14" \
#     "bitsandbytes>=0.45" "accelerate>=1.2" datasets
# ```

# %% Settings. Edit these, then run the rest top to bottom.
import os
from pathlib import Path

REPO_URL = "https://github.com/YOUR_USER/SQL_generator.git"  # the repo that holds data/training/
REPO_DIR = Path("/content/SQL_generator")  # Kaggle: /kaggle/working/SQL_generator
TRAIN_FILE = REPO_DIR / "data" / "training" / "train.jsonl"
OUT_DIR = Path("/content/qwen3-4b-sql-lora")  # adapter goes here
MERGED_DIR = Path("/content/qwen3-4b-sql-merged")  # 16-bit merged model goes here
BASE_MODEL = "Qwen/Qwen3-4B-Instruct-2507"
MAX_SEQ_LEN = 2048
EPOCHS = 2
LEARNING_RATE = 2e-4
BATCH_SIZE = 2
GRAD_ACCUM = 8  # effective batch 16
LORA_R = 16
LORA_ALPHA = 32
LORA_DROPOUT = 0.05
SEED = 42

# %% Clone the repo (skip if you already uploaded it to /content).
if not REPO_DIR.exists():
    os.system(f"git clone --depth 1 {REPO_URL} {REPO_DIR}")
assert TRAIN_FILE.exists(), f"missing {TRAIN_FILE}: generate it or upload it first"

# %% Build the dataset.
# Each line of train.jsonl is already a chat example built by the repo's prompt builder
# (t2sql.generation.prompt.build_messages, the same one production uses):
#   {"messages": [{"role": "system", ...}, {"role": "user", ...},
#                 {"role": "assistant", "content": "{\"sql\": ..., \"assumptions\": [...]}"}]}
# We do NOT rebuild prompts here. The last message (assistant) is the target.
import json  # noqa: E402
import sys  # noqa: E402

from datasets import Dataset  # noqa: E402

sys.path.insert(0, str(REPO_DIR))
from training.masking import encode_example  # noqa: E402  (labels = -100 on system/user tokens)
from transformers import AutoTokenizer  # noqa: E402

tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)
if tokenizer.pad_token is None:
    tokenizer.pad_token = tokenizer.eos_token
with TRAIN_FILE.open(encoding="utf-8") as handle:
    rows = [json.loads(line) for line in handle if line.strip()]
# Masking is done by us, not by trl, so it does not depend on the trl version. Over-long
# examples raise instead of being cut (cutting would remove the answer).
dataset = Dataset.from_list([encode_example(tokenizer, r["messages"], MAX_SEQ_LEN) for r in rows])
dataset = dataset.shuffle(seed=SEED)
print("training examples:", len(dataset))

# %% Load the base model in 4-bit and the tokenizer.
import torch  # noqa: E402
from transformers import AutoModelForCausalLM, BitsAndBytesConfig  # noqa: E402

assert torch.cuda.is_available(), "no GPU: switch the Colab runtime to T4 (or Kaggle GPU)"

bnb_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_quant_type="nf4",
    bnb_4bit_compute_dtype=torch.float16,  # T4 has no bfloat16; use bfloat16 on A100/L4
    bnb_4bit_use_double_quant=True,
)
model = AutoModelForCausalLM.from_pretrained(
    BASE_MODEL,
    quantization_config=bnb_config,
    device_map={"": 0},
    torch_dtype=torch.float16,
)
model.config.use_cache = False

# %% LoRA config and trainer (plain transformers Trainer + peft: stable APIs, no trl needed).
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training  # noqa: E402
from transformers import Trainer, TrainingArguments  # noqa: E402

lora_config = LoraConfig(
    r=LORA_R,
    lora_alpha=LORA_ALPHA,
    lora_dropout=LORA_DROPOUT,
    bias="none",
    task_type="CAUSAL_LM",
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
)
model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
model = get_peft_model(model, lora_config)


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


training_args = TrainingArguments(
    output_dir=str(OUT_DIR / "checkpoints"),
    num_train_epochs=EPOCHS,
    per_device_train_batch_size=BATCH_SIZE,
    gradient_accumulation_steps=GRAD_ACCUM,
    learning_rate=LEARNING_RATE,
    lr_scheduler_type="cosine",
    warmup_ratio=0.03,
    fp16=True,  # set bf16=True on Ampere or newer
    logging_steps=10,
    save_strategy="no",  # we save the final adapter ourselves below
    gradient_checkpointing=True,
    seed=SEED,
    report_to="none",
    remove_unused_columns=False,
)
trainer = Trainer(model=model, args=training_args, train_dataset=dataset, data_collator=collate)

# %% Train.
trainer.train()

# %% Save the LoRA adapter (small, a few hundred MB at most; this is what you download).
OUT_DIR.mkdir(parents=True, exist_ok=True)
trainer.model.save_pretrained(str(OUT_DIR / "adapter"))
tokenizer.save_pretrained(str(OUT_DIR / "adapter"))
print("adapter saved to", OUT_DIR / "adapter")

# %% Merge the adapter into 16-bit weights. Reload the base in fp16 (not 4-bit) to merge cleanly.
from peft import PeftModel  # noqa: E402

del trainer, model
torch.cuda.empty_cache()
base = AutoModelForCausalLM.from_pretrained(BASE_MODEL, torch_dtype=torch.float16, device_map="cpu")
merged = PeftModel.from_pretrained(base, str(OUT_DIR / "adapter")).merge_and_unload()
MERGED_DIR.mkdir(parents=True, exist_ok=True)
merged.save_pretrained(str(MERGED_DIR), safe_serialization=True)
tokenizer.save_pretrained(str(MERGED_DIR))
print("merged 16-bit model saved to", MERGED_DIR)

# %% GGUF export (run these as shell commands; they are not Python).
# The GGUF is what llama-server serves here. Quantise to Q4_K_M, the same format as the baseline.
#
#   !git clone --depth 1 https://github.com/ggml-org/llama.cpp /content/llama.cpp
#   !pip -q install -r /content/llama.cpp/requirements/requirements-convert_hf_to_gguf.txt
#   !python /content/llama.cpp/convert_hf_to_gguf.py /content/qwen3-4b-sql-merged \
#        --outtype f16 --outfile /content/qwen3-4b-sql-f16.gguf
#   # Build llama-quantize (CPU is enough):
#   !cd /content/llama.cpp && cmake -B build && \
#        cmake --build build --config Release --target llama-quantize -j
#   !/content/llama.cpp/build/bin/llama-quantize /content/qwen3-4b-sql-f16.gguf \
#        /content/qwen3-4b-sql-Q4_K_M.gguf Q4_K_M
#
# Download qwen3-4b-sql-Q4_K_M.gguf and the adapter folder to your PC. Do NOT commit them to git.
# Put the GGUF in models/ (gitignored) and serve it with the repo's llama-server script.

# %% [markdown]
# ## Evaluation (on your PC, not in Colab)
# 1. Serve the quantised GGUF you just exported:
#    `MODEL=models/<your-finetune>/qwen3-4b-sql-Q4_K_M.gguf bash scripts/start_llama.sh`
# 2. Run the dev split and compare against the base-model numbers in docs/results/:
#    `python scripts/run_baseline.py --split dev`
# Only evaluate the quantised GGUF that is actually served.
# Tune on dev; spend the test split rarely.
