import release_config


def test_identity():
    config = release_config.load({})
    assert (config.owner, config.repo, config.base_branch, config.main_branch, config.release_pr_label) == (
        "CMSgov", "qpp-measures-data", "develop", "master", "release-pr"
    )
    assert config.full_name == "CMSgov/qpp-measures-data"


def test_env_overrides():
    config = release_config.load({
        "GITHUB_OWNER": "me", "GITHUB_REPO": "fork", "RELEASE_BASE_BRANCH": "dev",
        "RELEASE_MAIN_BRANCH": "trunk", "RELEASE_PR_LABEL": "rel",
    })
    assert (config.owner, config.repo, config.base_branch, config.main_branch, config.release_pr_label) == (
        "me", "fork", "dev", "trunk", "rel"
    )


def test_empty_env_value_uses_default():
    assert release_config.load({"GITHUB_REPO": ""}).repo == "qpp-measures-data"


def test_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("GITHUB_REPO", "from-env")
    assert release_config.load().repo == "from-env"
