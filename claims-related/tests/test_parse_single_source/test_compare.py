import json
import subprocess
import sys

import pytest

from single_source.compare import compare_two_jsons


def write_source(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def measure(*codes, description=None):
    result = {
        "performanceOptions": [
            {
                "optionGroup": "1",
                "optionType": code,
                "qualityCodes": [{"code": code}],
            }
            for code in codes
        ]
    }
    if description is not None:
        result["description"] = description
    return result


def test_report_groups_changed_added_and_removed_measures(tmp_path):
    first = write_source(
        tmp_path / "first<script>.json",
        {
            "001": measure("a", description="old <script>"),
            "002": measure("b"),
            "004": measure("d"),
        },
    )
    second = write_source(
        tmp_path / "second.json",
        {
            "001": measure("a", description="new <script>"),
            "003": measure("c"),
            "004": measure("d"),
        },
    )
    output = tmp_path / "report.html"

    assert compare_two_jsons(first, second, output) is False
    report = output.read_text(encoding="utf-8")
    assert "3 of 4 measures differ; 1 unchanged." in report
    assert "001 (Changed)" in report
    assert "002 (Removed)" in report
    assert "003 (Added)" in report
    assert "004 (Changed)" not in report
    assert (
        '<h2>Added measure IDs (1)</h2>\n<ul><li><a href="#measure-2">003</a></li></ul>'
        in report
    )
    assert (
        '<h2>Removed measure IDs (1)</h2>\n<ul><li><a href="#measure-1">002</a></li></ul>'
        in report
    )
    assert '<span class="diff_chg">old</span>' in report
    assert '<span class="diff_chg">new</span>' in report
    assert "&lt;script&gt;" in report
    assert "<script>" not in report
    assert "first&lt;script&gt;.json" in report
    assert 'href="#measure-0"' in report
    assert 'id="measure-0"' in report


def test_report_treats_performance_option_order_as_irrelevant(tmp_path):
    first = write_source(tmp_path / "first.json", {"001": measure("a", "b")})
    second = write_source(tmp_path / "second.json", {"001": measure("b", "a")})
    output = tmp_path / "report.html"

    assert compare_two_jsons(first, second, output) is True
    report = output.read_text(encoding="utf-8")
    assert "0 of 1 measures differ; 1 unchanged." in report
    assert "No differences found." in report
    assert "<h2>Added measure IDs (0)</h2>\n<p>None.</p>" in report
    assert "<h2>Removed measure IDs (0)</h2>\n<p>None.</p>" in report


def test_changed_measure_omits_unchanged_lines(tmp_path):
    first_measure = measure("unique-unchanged-code", description="old value")
    second_measure = measure("unique-unchanged-code", description="new value")
    first = write_source(tmp_path / "first.json", {"001": first_measure})
    second = write_source(tmp_path / "second.json", {"001": second_measure})
    output = tmp_path / "report.html"

    assert compare_two_jsons(first, second, output) is False
    report = output.read_text(encoding="utf-8")
    assert '<span class="diff_chg">old</span>' in report
    assert '<span class="diff_chg">new</span>' in report
    assert "unique-unchanged-code" not in report
    assert "performanceOptions" not in report


def test_report_protects_existing_files(tmp_path):
    first = write_source(tmp_path / "first.json", {"001": measure("a")})
    second = write_source(tmp_path / "second.json", {"001": measure("b")})
    output = tmp_path / "report.html"
    output.write_text("existing", encoding="utf-8")

    with pytest.raises(FileExistsError):
        compare_two_jsons(first, second, output)
    assert output.read_text(encoding="utf-8") == "existing"
    assert compare_two_jsons(first, second, output, overwrite=True) is False
    with pytest.raises(ValueError):
        compare_two_jsons(first, second, first, overwrite=True)
    assert json.loads(first.read_text(encoding="utf-8")) == {"001": measure("a")}


def test_report_escapes_measure_ids(tmp_path):
    first = write_source(tmp_path / "first.json", {"<script>": measure("a")})
    second = write_source(tmp_path / "second.json", {})
    output = tmp_path / "report.html"

    assert compare_two_jsons(first, second, output) is False
    report = output.read_text(encoding="utf-8")
    assert "&lt;script&gt; (Removed)" in report
    assert ">&lt;script&gt;</a>" in report
    assert "<script>" not in report


def test_comparison_cli(tmp_path):
    first = write_source(tmp_path / "first.json", {"001": measure("a")})
    second = write_source(tmp_path / "second.json", {"001": measure("b")})
    output = tmp_path / "report.html"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "single_source.compare",
            "--json-1",
            str(first),
            "--json-2",
            str(second),
            "--output-path",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Files differ" in result.stdout
    assert "001 (Changed)" in output.read_text(encoding="utf-8")
