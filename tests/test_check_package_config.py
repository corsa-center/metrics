"""tools/check_package_config.py, which metrics_packages' workflows run on
every package file (#171)."""

import re

import pytest
import yaml

from tools import check_package_config as check
from tools.check_package_config import KNOWN_KEYS, main

GOOD = """\
schema: 1
name: Tool
repo_type: github
repo_url: https://github.com/o/tool
"""


def test_the_docs_and_the_checker_list_the_same_keys():
    # docs/PACKAGE_CONFIG.md's YAML examples show every key a package file
    # can use, and no other.
    text = open("docs/PACKAGE_CONFIG.md", encoding="utf-8").read()
    documented = set()
    for block in re.findall(r"```ya?ml\n(.*?)```", text, re.DOTALL):
        data = yaml.safe_load(block)
        if isinstance(data, dict):
            documented |= set(data)
    assert sorted(documented - KNOWN_KEYS) == []
    assert sorted(KNOWN_KEYS - documented) == []


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A metrics_packages checkout: run from its root, as the workflows do."""
    monkeypatch.chdir(tmp_path)
    # Plain messages, not Actions annotations, even when the tests run on Actions.
    monkeypatch.setattr(check, "IN_ACTIONS", False)
    (tmp_path / "package_config").mkdir()

    def write(name, text):
        path = tmp_path / "package_config" / name
        path.write_text(text)
        return f"package_config/{name}"
    return write


def _run(capsys, *argv):
    status = main(list(argv))
    return status, capsys.readouterr().out


class TestCheck:
    def test_a_good_file_passes(self, repo, capsys):
        repo("o_tool.yaml", GOOD + "repo_branch: develop\nprimary_language: C\n")
        status, out = _run(capsys, "--strict")
        assert status == 0 and "Checked 1 file: 0 errors" in out

    def test_an_unknown_key_warns_and_fails_strict(self, repo, capsys):
        path = repo("o_tool.yaml", GOOD + "repo_brnch: develop\n")
        status, out = _run(capsys, path)
        assert status == 0 and "warning: key(s) not in the schema" in out
        status, out = _run(capsys, "--strict", path)
        assert status == 1 and "error: key(s) not in the schema: 'repo_brnch'" in out

    @pytest.mark.parametrize("extra,message", [
        ("repo_branch: 3\n", "repo_branch must be a string"),
        ("doi: not-a-doi\n", "doi must be a DOI"),
        ("mention_context: []\n", "mention_context must be a list of terms"),
        ("mention_names: TAU\n", "mention_names must be a list of names"),
        ("related_repositories: [nope]\n", "related_repositories must be a list of owner/repo"),
        ("indicators: [{section: Quality, label: x, value: 1}]\n", "indicators[0].section must be a metric path"),
        ("published: maybe\n", "published must be true or false"),
        ("homepage: ftp://x\n", "homepage must be a URL"),
    ])
    def test_a_bad_value_is_an_error(self, repo, capsys, extra, message):
        path = repo("o_tool.yaml", GOOD + extra)
        status, out = _run(capsys, "--strict", path)
        assert status == 1 and message in out

    def test_aliases_are_rejected(self, repo, capsys):
        path = repo("o_tool.yaml", GOOD + "description: &d text\nhomepage: *d\n")
        status, out = _run(capsys, path)
        assert status == 1 and "must not use YAML anchors or aliases" in out

    def test_a_name_or_repository_already_listed(self, repo, capsys):
        repo("o_tool.yaml", GOOD)
        path = repo("o_other.yaml", GOOD.replace("tool\n", "TOOL.git\n"))
        status, out = _run(capsys, path)
        assert "name 'Tool' is already used by" in out and "already lists" in out and status == 1

    def test_a_file_outside_the_directory(self, repo, tmp_path, capsys):
        repo("o_tool.yaml", GOOD)
        stray = tmp_path / "tool.yaml"
        stray.write_text(GOOD)
        status, out = _run(capsys, str(stray))
        assert status == 1 and "package files go in package_config/" in out

    def test_config_dir(self, repo, tmp_path, capsys, monkeypatch):
        repo("o_tool.yaml", GOOD)
        monkeypatch.chdir(tmp_path.parent)
        status, out = _run(capsys, "--strict", "--config-dir", str(tmp_path / "package_config"))
        assert status == 0 and "Checked 1 file: 0 errors" in out

    def test_the_catalog_takes_its_schema_from_the_checker(self):
        from catalog import catalog
        assert catalog.PACKAGE_CONFIG_SCHEMA_VERSION == check.SCHEMA_VERSION
        assert catalog.REQUIRED is check.REQUIRED and catalog.KNOWN_KEYS is check.KNOWN_KEYS
