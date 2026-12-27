import pytest
import structlog

from transactor.server import observability


def test_logs_never_show_the_values_of_variables(
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = structlog.get_config()
    structlog.reset_defaults()
    observability.write_logs_as_json()
    try:
        token = "very-" + "secret"
        try:
            raise RuntimeError("it failed")
        except RuntimeError:
            structlog.get_logger().exception("problem", length=len(token))
    finally:
        structlog.configure(**before)
    written = capsys.readouterr().out
    assert "it failed" in written
    assert "very-secret" not in written
