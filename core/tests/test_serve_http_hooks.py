"""GET /get-claude-code-hooks and GET /get-cursor-hooks: each plugin's hook script and hook
list as a .tar.gz that a plugin unpacks over its own folder to update itself.

`client` comes from conftest.py.
"""

from __future__ import annotations

import io
import subprocess
import tarfile

import pytest
from api import serve_http

PLUGINS = serve_http.PLUGINS_DIR
HOSTED_LINE = "\nDEFAULT_URL=https://ratexp-core.azurewebsites.net\n"
ARCHIVES = [
    ("/get-claude-code-hooks", "claude-code", ["ratexp-claude.sh", ".claude-plugin/plugin.json"]),
    (
        "/get-cursor-hooks",
        "cursor",
        ["ratexp-cursor.sh", "hooks/hooks.json", ".cursor-plugin/plugin.json"],
    ),
]


def _unpacked(response) -> dict[str, tuple[tarfile.TarInfo, bytes]]:
    """Each member of the archive by its path: its header and its bytes."""
    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as archive:
        return {
            member.name: (member, archive.extractfile(member).read())
            for member in archive.getmembers()
        }


@pytest.mark.parametrize("path, plugin, files", ARCHIVES)
def test_each_archive_holds_exactly_the_hook_files_at_their_plugin_paths(
    client, path, plugin, files
):
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/gzip"
    assert f'filename="ratexp-{plugin}-hooks.tar.gz"' in response.headers["content-disposition"]
    assert list(_unpacked(response)) == files


@pytest.mark.parametrize("path, plugin, files", ARCHIVES)
def test_the_files_are_the_plugins_own_but_the_script_talks_to_this_core(
    client, path, plugin, files, monkeypatch
):
    # An update from a core keeps sending to that core, with nothing to configure.
    monkeypatch.setattr(serve_http, "PUBLIC_URL", "https://my-core.example")
    unpacked = _unpacked(client.get(path))
    for name in files:
        source = PLUGINS / plugin / name
        member, data = unpacked[name]
        assert member.mode == source.stat().st_mode & 0o777, "the script stays runnable"
        expected = source.read_text(encoding="utf-8")
        if name.endswith(".sh"):
            expected = expected.replace(HOSTED_LINE, "\nDEFAULT_URL=https://my-core.example\n")
        assert data.decode("utf-8") == expected


@pytest.mark.parametrize("plugin", ["claude-code", "cursor"])
def test_each_hook_script_holds_the_hosted_core_address_once(plugin):
    """The marketplace ships this default; a download from core puts its own address there."""
    [script] = (PLUGINS / plugin).glob("ratexp-*.sh")
    assert script.read_text(encoding="utf-8").count(HOSTED_LINE) == 1


@pytest.mark.parametrize("path, plugin, files", ARCHIVES)
def test_the_downloaded_script_is_valid_bash(client, path, plugin, files, tmp_path):
    script = tmp_path / files[0]
    script.write_bytes(_unpacked(client.get(path))[files[0]][1])
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
