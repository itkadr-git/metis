import pytest

from app.core.openai.model_registry import MODEL_SOURCE_KIND_GEMINI_API
from app.db.models import ModelSource, ModelSourceModel
from app.modules.model_sources.forwarding import SourceUsage
from app.modules.proxy.source_dispatch import source_usage_cost_usd


@pytest.mark.parametrize(
    ("output_rate", "cached_rate", "measured_cache", "output_reported", "expected"),
    [
        (4.0, 0.5, 800, True, 0.00082),
        (4.0, 0.5, 0, True, 0.00202),
        (4.0, 0.5, None, True, None),
        (4.0, None, None, True, 0.00202),
        (None, 0.5, 0, True, None),
        (4.0, 0.5, 0, False, None),
    ],
)
def test_gemini_log_prices_only_complete_observed_usage(
    output_rate: float | None,
    cached_rate: float | None,
    measured_cache: int | None,
    output_reported: bool,
    expected: float | None,
) -> None:
    model = "gemini/test"
    source = ModelSource(
        kind=MODEL_SOURCE_KIND_GEMINI_API,
        models=[
            ModelSourceModel(
                model=model,
                is_enabled=True,
                input_per_1m=2.0,
                output_per_1m=output_rate,
                cached_input_per_1m=cached_rate,
            )
        ],
    )
    usage = SourceUsage(
        input_tokens=1000,
        output_tokens=5 if output_reported else 0,
        cached_input_tokens=measured_cache or 0,
        cache_reported=measured_cache is not None,
        output_reported=output_reported,
    )
    assert source_usage_cost_usd(source, model, usage) is not None
    cost = source_usage_cost_usd(source, model, usage, for_log=True)
    if expected is None:
        assert cost is None
    else:
        assert cost == pytest.approx(expected)
