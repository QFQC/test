import pytest

from ashare.strategies.strategy_models import StrategySignal


@pytest.mark.parametrize("score", [float("nan"), float("inf"), float("-inf"), True, "bad"])
def test_strategy_signal_rejects_invalid_scores(score):
    with pytest.raises(ValueError, match="score"):
        StrategySignal("sh600000", __import__("datetime").date(2026, 1, 5), "buy", score=score)


@pytest.mark.parametrize(
    "weight",
    [float("nan"), float("inf"), float("-inf"), True, -0.1, 1.1, "bad"],
)
def test_strategy_signal_rejects_invalid_target_weights(weight):
    with pytest.raises(ValueError, match="target_weight"):
        StrategySignal(
            "sh600000",
            __import__("datetime").date(2026, 1, 5),
            "buy",
            target_weight=weight,
        )


def test_strategy_signal_normalizes_numeric_score_and_target_weight():
    signal = StrategySignal(
        "sh600000",
        __import__("datetime").date(2026, 1, 5),
        "buy",
        score="1.25",
        target_weight="0.2",
    )
    assert signal.score == 1.25
    assert signal.target_weight == 0.2
