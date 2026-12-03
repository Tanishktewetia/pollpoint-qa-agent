from app.pipelines.survey_pipeline import _failure_reason


def test_key_error_diagnostic_names_missing_internal_field_and_stage_only():
    error = KeyError("selector")
    error.add_note("survey_node:fill_answer")
    message = _failure_reason(error)
    assert "fill answer" in message
    assert "selector" in message
    assert "required field" in message
    assert "cookie" not in message.lower()


def test_key_error_diagnostic_suppresses_untrusted_non_identifier_key():
    message = _failure_reason(KeyError("https://private.example/path"))
    assert "unknown field" in message
    assert "private.example" not in message


def test_other_browser_errors_are_actionable_without_exception_data():
    error = RuntimeError("https://private.example/cookie?token=secret")
    error.add_note("survey_node:open_survey")
    message = _failure_reason(error)
    assert "open survey" in message
    assert "RuntimeError" in message
    assert "private.example" not in message and "secret" not in message
