import json
import pytest
import analyzer
from demo import fixture_result, Response


@pytest.fixture
def good():
    return fixture_result(
        "today", 67, "Синтетическое описание.", "Проверяемый набор фактов."
    )


@pytest.mark.parametrize("verdict", ["trash", "maybe", "today", "urgent"])
@pytest.mark.parametrize("strength", [0, 34, 35, 59, 60, 67, 84, 85, 91, 100])
def test_boundaries(good, verdict, strength):
    good.update(verdict=verdict, news_strength=strength)
    valid = {
        "trash": 0 <= strength <= 34,
        "maybe": 35 <= strength <= 59,
        "today": 60 <= strength <= 100,
        "urgent": 85 <= strength <= 100,
    }[verdict]
    if valid:
        r = analyzer.validate_analysis_result_v2(good)
        assert r["score"] == round(strength / 10, 1)
    else:
        with pytest.raises(ValueError):
            analyzer.validate_analysis_result_v2(good)


@pytest.mark.parametrize(
    "field", ["confidence", "news_strength", "absurdity", "field_significance"]
)
@pytest.mark.parametrize("value", [True, None, -1, 101, 3.5, "50"])
def test_wrong_scores(good, field, value):
    good[field] = value
    with pytest.raises(ValueError):
        analyzer.validate_analysis_result_v2(good)


@pytest.mark.parametrize(
    "field",
    [
        "summary",
        "reason",
        "key_point",
        "confidence",
        "news_strength",
        "absurdity",
        "field_significance",
        "verdict",
    ],
)
def test_missing(good, field):
    del good[field]
    with pytest.raises(ValueError):
        analyzer.validate_analysis_result_v2(good)


@pytest.mark.parametrize(
    "field,limit", [("summary", 240), ("reason", 240), ("key_point", 180)]
)
def test_string_limits(good, field, limit):
    good[field] = "x" * limit
    analyzer.validate_analysis_result_v2(good)
    good[field] += "x"
    with pytest.raises(ValueError):
        analyzer.validate_analysis_result_v2(good)


def test_exact_fields(good):
    good["extra"] = "no"
    with pytest.raises(ValueError):
        analyzer.validate_analysis_result_v2(good)


@pytest.mark.parametrize(
    "shape",
    [
        [],
        {},
        None,
        {"choices": []},
        {"choices": {}},
        {"choices": [{}]},
        {"choices": [{"message": {}}]},
        {"choices": [{"message": {"content": None}}]},
    ],
)
def test_provider_envelope(shape):
    with pytest.raises(analyzer.AnalysisProcessingError) as e:
        analyzer._extract_openai_content(Response(200, shape))
    assert e.value.error_type == "provider_response_error"


def test_secret_scrub(monkeypatch):
    canary = "test-only-" + "".join(str(i) for i in range(15))
    monkeypatch.setenv("OPENAI_API_KEY", canary)
    assert canary not in analyzer.sanitize_diagnostic("debug " + canary)
    assert canary not in analyzer.sanitize_diagnostic("Authorization: Bearer " + canary)
    assert (
        len(analyzer._safe_provider_response_body(Response(200, {"body": "x" * 9000})))
        <= 4096
    )
