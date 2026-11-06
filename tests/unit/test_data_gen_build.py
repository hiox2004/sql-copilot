import sys
from collections import Counter, namedtuple
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))
from training.data_gen import build_dataset as bd  # noqa: E402

Candidate = namedtuple("Candidate", "question sql pattern tables")


def test_stratify_caps_share_per_pattern():
    cands = [Candidate(f"q{i}", f"s{i}", "a", ()) for i in range(500)]
    for p in "bcdefgh":
        cands += [Candidate(f"{p}{i}", f"{p}{i}", p, ()) for i in range(40)]
    out = bd.stratify(cands, 0.15)
    counts = Counter(c.pattern for c in out)
    assert max(counts.values()) <= 0.15 * len(out)
    assert counts["b"] == 40
