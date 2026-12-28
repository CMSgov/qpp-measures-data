from unittest.mock import patch

from draft_release import __main__ as cli


def test_main_passes_env_repo_settings_to_drafter(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_OWNER", "o")
    monkeypatch.setenv("GITHUB_REPO", "r")
    monkeypatch.setenv("RELEASE_BASE_BRANCH", "b")

    with patch.object(cli, "ReleaseDrafter") as drafter:
        drafter.return_value.run.return_value = "url"
        assert cli.main() == 0
        drafter.assert_called_once_with(token="t", owner="o", repo="r", branch="b")


def test_main_defaults_to_measures_data_repo(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    for key in ("GITHUB_OWNER", "GITHUB_REPO", "RELEASE_BASE_BRANCH"):
        monkeypatch.delenv(key, raising=False)

    with patch.object(cli, "ReleaseDrafter") as drafter:
        drafter.return_value.run.return_value = "url"
        assert cli.main() == 0
        drafter.assert_called_once_with(
            token="t", owner="CMSgov", repo="qpp-measures-data", branch="develop"
        )
