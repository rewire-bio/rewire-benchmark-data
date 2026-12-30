import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import repo  # noqa: E402

README = """# Model

Results on the benchmark:

| Model | AUROC | **F1** |
|:------|------:|:------:|
| [Ours](https://example.org) | 0.91 | 0.80 |
| `Baseline` | 0.85 | a \\| b |

Not a table: a | b

```
| in | code |
|----|------|
| 1  | 2    |
```

| Split | n |
|---|---|
| test | 12 |
"""

TREE = {"tree": [
    {"path": "README.md", "type": "blob", "size": 900},
    {"path": "results/summary.csv", "type": "blob", "size": 50},
    {"path": "data/raw/reads.tsv", "type": "blob", "size": 50},
    {"path": "results/huge.csv", "type": "blob", "size": repo.MAX_BYTES + 1},
    {"path": "docs/install.md", "type": "blob", "size": 10},
    {"path": "docs/benchmark.md", "type": "blob", "size": 10},
    {"path": "results", "type": "tree"},
    {"path": "src/main.py", "type": "blob", "size": 10},
]}


def web(pages):
    asked = []

    def get(url):
        asked.append(url)
        return pages.get(url)
    return get, asked


def test_repository_urls():
    assert repo.parse("https://github.com/Lab/tool.git") == ("Lab", "tool")
    assert repo.parse("git@github.com:lab/tool") == ("lab", "tool")
    assert repo.parse("https://github.com/lab/tool/tree/main/results") == ("lab", "tool")
    assert repo.parse("https://gitlab.com/lab/tool") is None


def test_plan_pins_the_commit_and_orders_result_files_first():
    api = "https://api.github.com/repos/lab/tool"
    get, asked = web({f"{api}/commits/HEAD": json.dumps({"sha": "abc123"}).encode(),
                      f"{api}/git/trees/abc123?recursive=1": json.dumps(TREE).encode()})
    planned = repo.plan("https://github.com/lab/tool", get)
    assert planned == {"repository": "https://github.com/lab/tool", "commit": "abc123", "truncated": False,
                       "paths": ["README.md", "docs/benchmark.md", "results/summary.csv", "data/raw/reads.tsv"]}
    assert repo.plan("https://example.org/x", get) is None
    assert repo.plan("https://github.com/lab/missing", get) is None
    get, _ = web({f"{api}/commits/HEAD": json.dumps({"sha": "abc123"}).encode()})
    assert repo.plan("https://github.com/lab/tool", get) is None


def test_plan_says_when_files_were_left_out():
    api = "https://api.github.com/repos/lab/tool"
    many = {"tree": [{"path": f"results/t{i:03}.csv", "type": "blob", "size": 5} for i in range(repo.MAX_FILES + 3)]}
    get, _ = web({f"{api}/commits/HEAD": json.dumps({"sha": "s"}).encode(),
                  f"{api}/git/trees/s?recursive=1": json.dumps(many).encode()})
    planned = repo.plan("https://github.com/lab/tool", get)
    assert len(planned["paths"]) == repo.MAX_FILES and planned["truncated"]


def test_markdown_tables_are_read_as_printed():
    tables = repo.markdown_tables(README)
    assert tables == [[["Model", "AUROC", "F1"], ["Ours", "0.91", "0.80"], ["Baseline", "0.85", "a | b"]],
                      [["Split", "n"], ["test", "12"]]]
    assert repo.markdown_tables("| a | b |\n| 1 | 2 |\n| 3 | 4 |\n") == []


def test_files_come_from_the_pinned_commit():
    raw = "https://raw.githubusercontent.com/lab/tool/abc123"
    get, asked = web({f"{raw}/README.md": README.encode(), f"{raw}/results/summary.csv": b"model,auroc\nOurs,0.91\n",
                      f"{raw}/results/cell%20lines.csv": b"a,b\n1,2\n",
                      f"{raw}/results/per_read.tsv": b"read\tscore\n" + b"r\t0.5\n" * repo.MAX_CELLS})
    planned = {"repository": "https://github.com/lab/tool", "commit": "abc123",
               "paths": ["README.md", "results/summary.csv", "results/gone.csv", "results/cell lines.csv", "results/per_read.tsv"]}
    got = repo.files(planned, get)
    assert [f["path"] for f in got] == ["README.md.table-1.csv", "README.md.table-2.csv", "results/summary.csv",
                                        "results/cell lines.csv"]
    assert got[0]["bytes"] == b"Model,AUROC,F1\nOurs,0.91,0.80\nBaseline,0.85,a | b\n"
    assert got[0]["origin"] == f"{raw}/README.md" and got[2]["bytes"].startswith(b"model,auroc")
    assert all(url.startswith(raw) for url in asked)


def test_cells_handles_malformed_csv_without_crashing():
    assert repo.cells(b"a\n" + b"x" * 200_000, False) > repo.MAX_CELLS
    assert repo.cells(b"a,b\n1,line\rbreak\n", False) == 5
