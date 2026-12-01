"""Held-out split wiring (entry 050): argument guards, golden selection and examples leak rules.

Fakes only: no database, no model, no held-out content. The golden loader is replaced by a fake
that returns made-up items keyed by directory name, so nothing under data/eval/ is read here.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import run_consistency_eval as rc  # noqa: E402
import run_rag_eval as rre  # noqa: E402

from t2sql.retrieval.examples import Example, ExampleStore, examples_for_eval  # noqa: E402
from t2sql.validation.golden import GoldenItem  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402


def _item(i: int, template: str) -> GoldenItem:
    return GoldenItem(
        id=f"fake_{i:03d}",
        template=template,
        question=f"fake question number {i}",
        sql="SELECT 1",
        difficulty="easy",
    )


FAKE = {
    "golden": [_item(i, f"fake_tpl_{i}") for i in range(60)],
    "hard": [_item(100 + i, "hard_tpl") for i in range(5)],
    "northwind": [_item(200 + i, "nw_tpl") for i in range(4)],
}


@pytest.fixture
def fake_golden(monkeypatch):
    def fake_loader(directory: Path):
        return list(FAKE[Path(directory).name])

    monkeypatch.setattr(rre, "load_all_golden", fake_loader)
    return FAKE


# ---- golden selection ------------------------------------------------------------------------


def test_dev_and_test_are_the_template_split_of_the_golden_dir(fake_golden):
    dev, all_golden = rre.load_eval_items("dev", REPO)
    test, _ = rre.load_eval_items("test", REPO)
    assert {g.template for g in dev}.isdisjoint({g.template for g in test})
    assert all(split_of(g.template) == "dev" for g in dev)
    assert all(split_of(g.template) == "test" for g in test)
    assert len(dev) + len(test) == len(all_golden) == 60


def test_hard_and_northwind_take_every_item_of_their_dir_and_leak_check_both_sides(fake_golden):
    hard, leak = rre.load_eval_items("hard", REPO)
    assert [g.id for g in hard] == [g.id for g in FAKE["hard"]]
    assert {g.id for g in FAKE["golden"]} <= {g.id for g in leak}
    assert {g.id for g in FAKE["hard"]} <= {g.id for g in leak}
    nw, _ = rre.load_eval_items("northwind", REPO)
    assert len(nw) == 4


# ---- argument guards (parser errors happen before any database or model access) -------------


def _rag_args(argv):
    parser = rre.build_parser()
    args = parser.parse_args(argv)
    return parser, args


def test_held_out_rag_run_needs_allow_test():
    parser, args = _rag_args(["--split", "hard", "--examples", "3"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


def test_northwind_rag_run_is_zero_shot_only():
    parser, args = _rag_args(
        ["--split", "northwind", "--allow-test", "--examples", "3", "--profile", "northwind"]
    )
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


def test_northwind_rag_run_needs_its_profile():
    parser, args = _rag_args(["--split", "northwind", "--allow-test", "--examples", "0"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


V4 = ["--refusal-contract", "--placeholder-guard"]


def test_held_out_rag_run_needs_the_v4_contract_with_the_placeholder_guard():
    parser, args = _rag_args(["--split", "hard", "--allow-test", "--examples", "3"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)
    parser, args = _rag_args(
        ["--split", "hard", "--allow-test", "--examples", "3", "--refusal-contract"]
    )
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


def test_held_out_rag_run_with_allow_test_passes_validation():
    parser, args = _rag_args(["--split", "hard", "--allow-test", "--examples", "3", *V4])
    rre.validate_args(parser, args)  # no exception
    parser, args = _rag_args(
        ["--split", "northwind", "--allow-test", "--examples", "0", "--profile", "northwind", *V4]
    )
    rre.validate_args(parser, args)


def test_placeholder_guard_needs_the_contract():
    parser, args = _rag_args(["--examples", "3", "--placeholder-guard"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


def test_dev_rag_run_is_unchanged_by_the_new_guards():
    parser, args = _rag_args(["--split", "dev", "--examples", "3"])
    rre.validate_args(parser, args)


@pytest.mark.parametrize(
    "argv",
    [
        ["--split", "hard", "--label", "x"],  # no --allow-test
        ["--split", "hard", "--allow-test"],  # no --regenerate-greedy
        ["--split", "hard", "--allow-test", "--regenerate-greedy", *V4],  # no explicit --label
        ["--split", "hard", "--allow-test", "--regenerate-greedy", "--label", "h",
         "--refusal-contract"],  # no placeholder guard
        ["--split", "northwind", "--allow-test", "--regenerate-greedy", "--label", "n",
         "--examples", "3", "--profile", "northwind", *V4],  # zero-shot only
        ["--split", "northwind", "--allow-test", "--regenerate-greedy", "--label", "n",
         "--examples", "0", *V4],  # wrong profile
        ["--split", "test", "--regenerate-greedy", "--label", "t", *V4],  # no --allow-test
    ],
)
def test_consistency_held_out_guards(argv):
    with pytest.raises(SystemExit):
        rc.main(argv)


def test_consistency_dev_default_label_is_unchanged():
    args = rc.build_parser().parse_args([])
    assert args.split == "dev" and args.label is None and args.profile == "saas"


# ---- examples leak rule -----------------------------------------------------------------------


@pytest.mark.parametrize("split", ["hard", "northwind"])
def test_examples_for_eval_accepts_held_out_names_and_drops_their_items(split):
    gold = [_item(1, "t")]
    same = Example(question=gold[0].question, sql=gold[0].sql, tables=("t",), template=None)
    other = Example(question="an unrelated question", sql="SELECT 2", tables=(), template=None)
    base = ExampleStore([same, other])
    kept = examples_for_eval(split, base, gold).examples
    assert [e.question for e in kept] == ["an unrelated question"]


def test_examples_for_eval_still_refuses_unknown_splits():
    with pytest.raises(ValueError):
        examples_for_eval("train", ExampleStore([]), [])
