import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]


def load_pr_buildspec():
    return yaml.safe_load((ROOT / "buildspec/buildspec-type-coverage.yml").read_text())


@pytest.fixture
def pr_build(tmp_path):
    checkout = tmp_path / "pr checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", checkout], check=True)
    subprocess.run(["git", "-C", checkout, "-c", "user.name=Test", "-c", "user.email=test@example.net",
                    "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Fixture"], check=True)
    sha = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip()
    (checkout / "scripts").mkdir()
    (checkout / "scripts/check_pr_labels.py").write_text('raise SystemExit("PR policy script was executed")\n')
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    (trusted / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    runner = trusted / "evaluate"
    runner.write_text('''#!/bin/sh
[ "$PWD" = "$(dirname "$0")" ] || { echo "Evaluator must run in the trusted directory" >&2; exit 1; }
[ "$POLICY_STATUS" = 0 ] || exit "$POLICY_STATUS"
printf "%s\\n" "$POLICY_RESULT"
''')
    runner.chmod(0o755)

    result = {"policy": "passed", "repository": "CMSgov/qpp-measures-data", "pr_number": 123,
              "head_sha": sha, "base_ref": "develop"}
    env = {"PATH": os.environ["PATH"], "CODEBUILD_SRC_DIR": str(checkout),
           "CODEBUILD_RESOLVED_SOURCE_VERSION": sha, "CODEBUILD_WEBHOOK_TRIGGER": "pr/123",
           "POLICY_STATUS": "0"}

    def run(*, fail_command=""):
        phases = load_pr_buildspec()["phases"]
        calls = tmp_path / "test-commands"
        setup = f"""
export TEST_COMMANDS={shlex.quote(str(calls))}
do_test() {{
    printf '%s\\n' "$*" >> "$TEST_COMMANDS"
    [ "$*" != {shlex.quote(fail_command)} ]
}}
npm() {{ do_test npm "$@"; }}
uv() {{ do_test uv "$@"; }}
pip() {{ do_test pip "$@"; }}
python3() {{ {shlex.quote(sys.executable)} "$@"; }}
"""
        (checkout / "buildspec/draft_release").mkdir(parents=True, exist_ok=True)

        def phase(name):
            return "\n".join(phases.get(name, {}).get("commands", []))

        commands = "\n".join(phase(name) for name in ("pre_build", "build"))
        command = setup + "\n(\nset -e\n" + commands + "\n)\nstatus=$?\n"
        # Model CodeBuild's failed status even if a post_build phase exists.
        command += phase("post_build") + "\nexit \"$status\"\n"
        process = subprocess.run(["sh", "-c", command.replace("/opt/qpp-measures-data-pr", str(trusted))],
                                 cwd=checkout, env={**env, "POLICY_RESULT": json.dumps(result)},
                                 text=True, capture_output=True)
        return process, calls.read_text().splitlines() if calls.exists() else []

    return run, env, result, runner


@pytest.mark.parametrize("base", ["develop", "master", "another-branch"])
def test_pr_build_requires_trusted_policy_on_all_bases(pr_build, base):
    run, env, result, _ = pr_build
    result["base_ref"] = base
    if base == "master":
        del env["CODEBUILD_WEBHOOK_TRIGGER"]
        env.update(PR_NUMBER="123", EXPECTED_HEAD_SHA=result["head_sha"])

    process, calls = run()
    assert process.returncode == 0, process.stdout + process.stderr
    if base in ("develop", "master"):
        assert "npm ci" in calls
        assert "npm test" in calls
        assert any(command.startswith("uv run ") and "pytest scripts/tests" in command for command in calls)
        assert "uv sync --frozen --extra dev" in calls
        assert "uv run pytest" in calls
    else:
        assert not calls


@pytest.mark.parametrize("failure", ["missing-evaluator", "evaluator-failed", "denied", "wrong-head",
                                     "wrong-pr", "wrong-repo", "wrong-checkout", "missing-expected-head"])
def test_policy_failure_cannot_be_masked_by_post_build(pr_build, failure):
    run, env, result, runner = pr_build
    if failure == "missing-evaluator":
        runner.unlink()
    elif failure == "evaluator-failed":
        env["POLICY_STATUS"] = "1"
    elif failure == "denied":
        result["policy"] = "failed"
    elif failure == "wrong-head":
        result["head_sha"] = "0" * 40
    elif failure == "wrong-pr":
        result["pr_number"] = 124
    elif failure == "wrong-repo":
        result["repository"] = "wrong/repo"
    elif failure == "wrong-checkout":
        env["CODEBUILD_RESOLVED_SOURCE_VERSION"] = "0" * 40
    else:
        del env["CODEBUILD_WEBHOOK_TRIGGER"]
        env["PR_NUMBER"] = "123"

    process, calls = run()
    assert process.returncode != 0
    assert not calls
    assert "PR policy script was executed" not in process.stderr


def test_test_failure_cannot_be_masked_by_post_build(pr_build):
    run, _, _, _ = pr_build
    process, calls = run(fail_command="npm test")
    assert process.returncode != 0
    assert "npm test" in calls


def test_pr_buildspec_does_not_load_release_secrets_or_report_status():
    spec = load_pr_buildspec()
    assert not spec.get("env", {}).get("secrets-manager")
    assert not spec.get("env", {}).get("parameter-store")
    assert "post_build" not in spec["phases"]
    assert spec["phases"]["install"]["runtime-versions"] == {"nodejs": 24, "python": 3.12}


def test_prepare_buildspec_runs_one_locked_job_and_propagates_failure(tmp_path):
    spec = yaml.safe_load((ROOT / "buildspec/buildspec-prepare-release.yml").read_text())
    trusted = tmp_path / "trusted checkout"
    (trusted / "scripts").mkdir(parents=True)
    (trusted / "scripts/prepare_release.py").write_text(
        "import sys\nassert sys.argv[1:] == ['prepare']\nraise SystemExit(23)\n"
    )
    commands = "\n".join(spec["phases"]["build"]["commands"])
    process = subprocess.run(["sh", "-ec", commands], cwd=tmp_path,
                              env={**os.environ, "CODEBUILD_SRC_DIR": str(trusted), "GH_PAT": "test-token"},
                             text=True, capture_output=True)
    assert process.returncode == 23, process.stdout + process.stderr
    assert "post_build" not in spec["phases"]


@pytest.mark.parametrize(("buildspec", "script", "args"), [
    ("buildspec-publish.yml", "publish_release.py", ["run"]),
    ("buildspec-publish-beta.yml", "publish_beta.py", ["run"]),
])
def test_publish_buildspec_uses_pinned_tools_and_propagates_failure(tmp_path, buildspec, script, args):
    spec = yaml.safe_load((ROOT / "buildspec" / buildspec).read_text())
    source = tmp_path / "source"
    source.mkdir()
    (source / "scripts").mkdir()
    (source / "scripts" / script).write_text('raise SystemExit("candidate script ran")')
    trusted = tmp_path / "trusted tools"
    (trusted / "scripts").mkdir(parents=True)
    (trusted / "scripts" / script).write_text(
        f"import sys\nassert sys.argv[1:] == {args!r}\nraise SystemExit(23)\n"
    )
    commands = "\n".join(spec["phases"]["build"]["commands"])
    process = subprocess.run(["sh", "-ec", commands.replace("/opt/qpp-measures-data-publish", str(trusted))],
                              cwd=source, env={**os.environ, "CODEBUILD_SRC_DIR": str(source), "GH_PAT": "test-token"},
                             text=True, capture_output=True)
    assert process.returncode == 23, process.stdout + process.stderr
    assert "post_build" not in spec["phases"]
    assert spec["phases"]["install"]["runtime-versions"] == {"nodejs": 24, "python": 3.12}

    install = "\n".join(spec["phases"]["install"]["commands"])
    stub_npm = 'npm() { [ "$*" = "--version" ] || return 24; echo "$NPM_VERSION"; }\n'
    for version, expected in [("11.17.0", 0), ("11.16.0", 1)]:
        result = subprocess.run(["sh", "-ec", stub_npm + install.replace("/opt/qpp-measures-data-publish", str(trusted))],
                                cwd=source, env={**os.environ, "NPM_VERSION": version}, text=True, capture_output=True)
        assert result.returncode == expected, result.stdout + result.stderr


@pytest.mark.parametrize("suffix", ["draft-release", "prepare-release", "publish", "publish-beta"])
@pytest.mark.parametrize("token", [None, ""])
def test_writer_buildspec_without_project_token_never_runs_entrypoint(tmp_path, suffix, token):
    spec = yaml.safe_load((ROOT / f"buildspec/buildspec-{suffix}.yml").read_text())
    (tmp_path / "buildspec/draft_release").mkdir(parents=True)
    for command in ("python3", "uv"):
        stub = tmp_path / command
        stub.write_text('#!/bin/sh\ntouch "$ENTRYPOINT_RAN"\n')
        stub.chmod(0o755)
    env = {key: value for key, value in os.environ.items() if key != "GH_PAT"}
    env.update(PATH=f"{tmp_path}:{env['PATH']}", ENTRYPOINT_RAN=str(tmp_path / "called"),
               CODEBUILD_SRC_DIR=str(tmp_path))
    if token is not None:
        env["GH_PAT"] = token
    commands = "\n".join(spec["phases"]["build"]["commands"])
    process = subprocess.run(["sh", "-ec", commands.replace("/opt/qpp-measures-data-publish", str(tmp_path))],
                             cwd=tmp_path, env=env, text=True, capture_output=True)
    assert process.returncode != 0 and "GH_PAT" in process.stderr
    assert not (tmp_path / "called").exists()
    assert "GH_PAT" not in spec.get("env", {}).get("secrets-manager", {})
