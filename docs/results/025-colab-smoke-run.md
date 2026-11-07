# 025 - First Colab smoke run, end to end (2026-11-07)

MEASURED on a free Colab T4 (15.36 GB), Qwen3-4B-Instruct-2507, arm A1, SMOKE=1 (50 train rows, 20 steps),
libraries as installed that day: transformers 5.22.1, peft 0.21.2 (0.19.1 pin), accelerate 1.15.0,
bitsandbytes 0.50.2, datasets 4.8.5, torch 2.14.1+cu130, llama.cpp tag b12175 (commit 9a1d03c).
Everything below is from the user's pasted notebook output. This validates the MECHANICS, not model quality.

What worked
- Data load: 50 train / 20 val / 20 val_paraphrase rows kept, 0 dropped over 4096 tokens; longest example
  1771 tokens (train), 1675 (val), 1749 (val_paraphrase). The trained text ends with the assistant JSON then <|im_end|>.
- 4-bit load, LoRA: 33,030,144 trainable of 4,055,498,240 parameters (0.8145%).
- Training: 20 steps in 15m17s INCLUDING 2 evals and 2 checkpoint publishes. Training loss 0.64 -> 0.001
  (50 rows memorised, expected), val loss 0.402 -> 0.522 and val_paraphrase loss 0.843 -> 0.956 (overfit, expected
  at 50 rows / 20 steps). Both eval metric names (eval_val_loss, eval_val_paraphrase_loss) are logged.
- Checkpoints went to local AND Drive ({'local': 'ok', 'drive': 'ok'}); best adapter saved to Drive;
  a re-run resumed from the newest checkpoint.
- Peak GPU memory (torch max allocated): 12.27 GB. The Colab log also showed one CUDA allocator OOM warning
  (free ~0.58 GB) that recovered: the T4 runs near full. Estimated longest A1 row ~1.9k tokens
  (chars/4.09), so expect ~13 GB. PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True is now set by default.
- Merge (new separate process, merge_adapter.py): base fp16 loaded on the GPU, GPU peak 8.39 GB, writing the
  8 GB model shard took 11m08s (slow Colab disk); no RAM crash.
- GGUF: convert_hf_to_gguf.py (b12175) exported model-f16.gguf (7.5 GiB, 398 tensors) in about 90 s;
  llama-quantize built with cmake (CUDA off) then produced Q4_K_M 2.4 GB and Q8_0 4.0 GB (Q8_0 in 82.7 s).

Bugs found by the run and fixed (commits b6bff0a, c6b2645, 19aa690)
1. transformers 5.x removed TrainingArguments.warmup_ratio -> warmup_steps (a float in [0,1) is a ratio).
2. Colab's old torchao (0.10.0) makes peft raise ImportError at PeftModel.from_pretrained -> uninstall it.
3. The in-process merge (fp16 base on CPU next to the training process) crashed free Colab on RAM
   -> merge is now its own process on the GPU.
4. The paraphrase gap was never printed (the Trainer calls the callback once per eval set) -> fixed.
5. `pip install -r llama.cpp/requirements/...` may downgrade transformers: use
   `pip install /content/llama.cpp/gguf-py sentencepiece protobuf` instead (worked).

Not yet verified
- A full-length run (loss behaviour, time per step at 3,066 rows, memory on the longest real rows).
- That the Q4_K_M/Q8_0 files load and serve on the laptop with llama-server, and how the tuned model scores.
- Free-Colab session limits for a multi-hour run (resume logic untested under a real disconnect).
