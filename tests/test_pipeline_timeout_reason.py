import pytest

from app.pipelines.survey_pipeline import _timeout_reason


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        ("Timeout waiting for locator('input[name=secret]')", "page element"),
        ("Timeout waiting for navigation after goto https://example.test/private", "page navigation"),
        ("Timeout 15000ms exceeded while clicking button", "respond to a click"),
        ("Timeout 15000ms exceeded", "browser operation"),
    ],
)
def test_timeout_reason_classifies_operation_without_echoing_page_details(details, expected):
    reason = _timeout_reason(Exception(details))

    assert expected in reason
    assert "secret" not in reason
    assert "example.test" not in reason
    assert "verify the site before retrying" in reason
