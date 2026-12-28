import os
from pathlib import Path
import subprocess

import pytest
import yaml


@pytest.mark.parametrize("build_success", [False, True])
def test_draft_buildspec_reports_only_cli_outcome(tmp_path, build_success):
    buildspec = Path(__file__).resolve().parents[3] / "buildspec-draft-release.yml"
    phases = yaml.safe_load(buildspec.read_text())["phases"]
    source = tmp_path / "source checkout"
    package = source / "buildspec/draft_release"
    package.mkdir(parents=True)
    uv = tmp_path / "uv"
    uv.write_text(
        '#!/bin/bash\n'
        '[[ "$PWD" == "$CODEBUILD_SRC_DIR/buildspec/draft_release" ]] &&\n'
        '[[ "$PYTHONPATH" == "$CODEBUILD_SRC_DIR/scripts" && "$GITHUB_TOKEN" == "$GH_PAT" ]] &&\n'
        '[[ "$*" == "run python -m draft_release" ]] || exit 97\n'
        'exit "$CLI_STATUS"\n'
    )
    uv.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CODEBUILD_SRC_DIR": str(source),
           "GH_PAT": "placeholder", "CLI_STATUS": "0" if build_success else "1"}

    build = subprocess.run(["bash", "-ec", "\n".join(phases["build"]["commands"])],
                           env=env, capture_output=True, text=True)
    assert build.returncode == int(not build_success), build.stderr
    # CodeBuild can enter post_build after a build failure.
    post = subprocess.run(["bash", "-ec", "\n".join(phases.get("post_build", {}).get("commands", []))],
                          env=env, capture_output=True, text=True, check=True)
    assert "Draft release updated" not in post.stdout
