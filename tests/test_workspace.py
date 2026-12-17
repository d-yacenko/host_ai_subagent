from pathlib import Path

import pytest

from host_ai_subagent.config import LlamaSettings, load_settings
from host_ai_subagent.workspace import Workspace


def test_reads_only_the_requested_range(tmp_path):
    (tmp_path / "source.py").write_text("first\nsecond\nthird\n", encoding="utf-8")
    workspace = Workspace(tmp_path)
    assert workspace.invoke("find_files", '{"query":"SOURCE"}') == {
        "paths": ["source.py"],
        "limited": False,
    }
    result = workspace.invoke(
        "read_lines", '{"path":"source.py","from_line":2,"lines":1}'
    )
    assert result["lines"] == ["second"]
    assert result["has_more"]
    assert result["source"]["from_line"] == result["source"]["to_line"] == 2
    assert len(result["source"]["sha256"]) == 64


def test_rejects_escape_invalid_arguments_and_unbounded_reads(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "notes.txt").write_text("data", encoding="utf-8")
    (root / "shortcut").symlink_to(outside, target_is_directory=True)
    (root / "notes.txt").symlink_to(outside / "notes.txt")
    (root / "too_big.txt").write_bytes(b"x" * (128 * 1024 + 1))
    workspace = Workspace(root)
    for path in [
        "../other/notes.txt",
        "shortcut/notes.txt",
        "notes.txt",
        ".env",
        "too_big.txt",
    ]:
        assert "error" in workspace.invoke("read_lines", f'{{"path":"{path}"}}')
    assert "error" in workspace.invoke("read_lines", '{"path":"notes.txt","lines":"1"}')
    assert "error" in workspace.invoke("run_shell", "{}")
    assert workspace.invoke("find_files", '{"query":"notes"}')["paths"] == []


@pytest.mark.parametrize(
    "base_url",
    ["http://localhost:80", "http://example.test:80", "http://user@127.0.0.1:80"],
)
def test_llama_only_accepts_direct_loopback_urls(base_url):
    with pytest.raises(ValueError, match="loopback"):
        LlamaSettings(base_url=base_url)


def test_example_resolves_workspace_next_to_config():
    settings = load_settings(Path("examples/subagent.toml"))
    assert settings.workspace.name == "workspace"
    assert settings.workspace.joinpath("pricing.py").is_file()
