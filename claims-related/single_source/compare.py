import argparse
import html
import json
from copy import deepcopy
from difflib import HtmlDiff
from pathlib import Path

from single_source.parser import read_json


def main():
    parser = argparse.ArgumentParser(
        description="Compare two single source JSON files."
    )
    parser.add_argument("--json-1", help="First single source JSON file")
    parser.add_argument("--json-2", help="Second single source JSON file")
    parser.add_argument("--output-path", default="comparison-report.html")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    equal = compare_two_jsons(
        args.json_1, args.json_2, args.output_path, overwrite=args.overwrite
    )
    print(
        f"Report written to {args.output_path}. Files {'match' if equal else 'differ'}."
    )


def compare_two_jsons(
    json_1: str,
    json_2: str,
    output_path: str = "comparison-report.html",
    *,
    overwrite: bool = False,
):
    """Write a measure-by-measure HTML report and return whether the files match."""
    output_path = Path(output_path)
    if output_path.resolve() in (Path(json_1).resolve(), Path(json_2).resolve()):
        raise ValueError("The output path must not be one of the input files")

    file_1 = read_and_sort_json(json_1)
    file_2 = read_and_sort_json(json_2)
    measure_ids = sorted(file_1.keys() | file_2.keys())
    differences = [
        measure_id
        for measure_id in measure_ids
        if measure_id not in file_1
        or measure_id not in file_2
        or file_1[measure_id] != file_2[measure_id]
    ]

    report = render_report(file_1, file_2, json_1, json_2, measure_ids, differences)
    with output_path.open("w" if overwrite else "x", encoding="utf-8") as output:
        output.write(report)
    return not differences


def read_and_sort_json(filepath: str):
    single_source = read_json(filepath)
    sorted_single_source = sort_single_source(single_source)
    return sorted_single_source


def sort_single_source(single_source: dict):
    sorted_source = deepcopy(single_source)
    for x in sorted_source.values():
        x.update(
            dict(
                performanceOptions=sorted(
                    x["performanceOptions"], key=sort_performance_options
                )
            )
        )
    return sorted_source


def sort_performance_options(key: dict):
    """
    Need to sort the performanceOptions list (json array) because the order is
    irrelevant for the performanceOptions.  Sort the array so if they have the same
    elements they pass as equal
    """
    x = [key.get("optionGroup"), key.get("optionType")]
    z = [x.get("code") for x in key.get("qualityCodes")]
    return x + z


def render_report(file_1, file_2, json_1, json_2, measure_ids, differences):
    first_name = html.escape(str(json_1))
    second_name = html.escape(str(json_2))
    sections = []
    links = []
    added_links = []
    removed_links = []
    for index, measure_id in enumerate(differences):
        if measure_id not in file_1:
            status = "Added"
        elif measure_id not in file_2:
            status = "Removed"
        else:
            status = "Changed"
        label = f"{html.escape(measure_id)} ({status})"
        links.append(f'<li><a href="#measure-{index}">{label}</a></li>')
        measure_link = (
            f'<li><a href="#measure-{index}">{html.escape(measure_id)}</a></li>'
        )
        if status == "Added":
            added_links.append(measure_link)
        elif status == "Removed":
            removed_links.append(measure_link)
        first_lines = (
            json.dumps(
                file_1[measure_id], indent=2, sort_keys=True, ensure_ascii=False
            ).splitlines()
            if measure_id in file_1
            else []
        )
        second_lines = (
            json.dumps(
                file_2[measure_id], indent=2, sort_keys=True, ensure_ascii=False
            ).splitlines()
            if measure_id in file_2
            else []
        )
        table = HtmlDiff(wrapcolumn=100).make_table(
            first_lines,
            second_lines,
            fromdesc=first_name,
            todesc=second_name,
            context=True,
            numlines=0,
        )
        sections.append(
            f'<section id="measure-{index}"><h2>{label}</h2>{table}</section>'
        )

    summary = (
        f"{len(differences)} of {len(measure_ids)} measures differ; "
        f"{len(measure_ids) - len(differences)} unchanged."
    )
    contents = f"<ul>{''.join(links)}</ul>" if links else "<p>No differences found.</p>"
    added = f"<ul>{''.join(added_links)}</ul>" if added_links else "<p>None.</p>"
    removed = f"<ul>{''.join(removed_links)}</ul>" if removed_links else "<p>None.</p>"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Single source comparison</title>
<style>
body {{ font-family: sans-serif; margin: 2em; }}
table.diff {{ border-collapse: collapse; width: 100%; font-family: monospace; }}
.diff th, .diff td {{ padding: 2px 6px; vertical-align: top; }}
.diff_header {{ background: #e0e0e0; }}
.diff_next {{ background: #eee; }}
.diff_add {{ background: #aaffaa; }}
.diff_chg {{ background: #ffff77; }}
.diff_sub {{ background: #ffaaaa; }}
section {{ overflow-x: auto; margin-top: 2em; }}
</style>
</head>
<body>
<h1>Single source comparison</h1>
<p>First: {first_name}<br>Second: {second_name}</p>
<p>{summary}</p>
<p>Added and removed are relative to the second file. Green: added; red: removed; yellow: changed.</p>
<h2>Added measure IDs ({len(added_links)})</h2>
{added}
<h2>Removed measure IDs ({len(removed_links)})</h2>
{removed}
<h2>All differences</h2>
{contents}
{"".join(sections)}
</body>
</html>
"""


if __name__ == "__main__":
    main()
