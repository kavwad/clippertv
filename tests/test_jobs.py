"""Background jobs start on production's Modal app, and never from the preview."""

from unittest.mock import patch

from clippertv import jobs


def test_spawn_is_a_no_op_off_modal():
    assert jobs.spawn("rebuild") is False


def test_spawn_starts_production_function_on_modal():
    with (
        patch("modal.is_local", return_value=False),
        patch("modal.Function.from_name") as from_name,
    ):
        assert jobs.spawn("first_import", "user-1") is True
    from_name.assert_called_once_with("clippertv", "first_import")
    from_name.return_value.spawn.assert_called_once_with("user-1")


def test_preview_never_spawns(monkeypatch):
    monkeypatch.setattr(jobs.EnvConfig, "PREVIEW", True)
    with (
        patch("modal.is_local", return_value=False),
        patch("modal.Function.from_name") as from_name,
    ):
        assert jobs.spawn("rebuild") is False
    from_name.assert_not_called()
