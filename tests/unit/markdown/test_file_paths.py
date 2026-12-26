"""File system paths as the URL paths of link and image targets, and back, on either system."""

from __future__ import annotations

import pytest

from md_doc_converter.markdown import file_paths


@pytest.mark.parametrize(
    ("path", "url", "windows"),
    [
        pytest.param("/home/me/my page.md", "/home/me/my%20page.md", False, id="linux"),
        pytest.param("docs/a#1?.png", "docs/a%231%3F.png", False, id="linux-relative"),
        pytest.param("/srv/a:b.png", "/srv/a%3Ab.png", False, id="linux-colon"),
        pytest.param(r"C:\Users\me\my page.md", "/C:/Users/me/my%20page.md", True, id="windows"),
        pytest.param(r"docs\a#1%.png", "docs/a%231%25.png", True, id="windows-relative"),
        pytest.param("C:\\", "/C:/", True, id="windows-drive"),
        pytest.param(r"\\server\share\doc.md", "//server/share/doc.md", True, id="windows-share"),
    ],
)
def test_a_file_path_is_a_url_path_and_back(path: str, url: str, windows: bool) -> None:
    assert file_paths.url_path(path, windows=windows) == url
    assert file_paths.file_path(url, windows=windows) == path


@pytest.mark.parametrize(
    ("path", "here", "elsewhere"),
    [
        pytest.param(r"\\host\share\a.png", r"C:\docs\spec.md", True, id="share-from-a-drive"),
        pytest.param(r"\\host\share\a.png", r"\\fs\team\spec.md", True, id="another-computer"),
        pytest.param(r"\\fs\other\a.png", r"\\fs\team\spec.md", True, id="another-share"),
        pytest.param(r"\\FS\Team\docs\a.png", r"\\fs\team\spec.md", False, id="the-same-share"),
        pytest.param(r"D:\a.png", r"\\fs\team\spec.md", False, id="a-drive"),
        pytest.param(r"..\a.png", r"\\fs\team\spec.md", False, id="relative"),
        pytest.param(r"\\?\UNC\fs\team\a.png", r"\\fs\team\spec.md", False, id="verbatim-share"),
        pytest.param(r"\\?\C:\docs\a.png", r"C:\docs\spec.md", False, id="verbatim-drive"),
        pytest.param(r"\??\UNC\host\share\a.png", r"C:\docs\spec.md", True, id="nt-share"),
        pytest.param(r"\\?\GLOBALROOT\Device\Mup\host\share", r"C:\spec.md", True, id="device"),
        pytest.param(
            r"\\.\C:\..\UNC\host\share\a.md", r"C:\docs\spec.md", True, id="device-up-over-a-drive"
        ),
        pytest.param(
            r"\\.\UNC\fs\team\..\..\host\share\a.png",
            r"\\fs\team\spec.md",
            True,
            id="device-up-over-a-share",
        ),
        pytest.param(
            r"\??\C:\..\UNC\host\share\a.png", r"C:\docs\spec.md", True, id="normalized-to-a-share"
        ),
    ],
)
def test_on_windows_a_path_on_another_share_is_elsewhere(
    path: str, here: str, elsewhere: bool
) -> None:
    assert file_paths.elsewhere(path, here, windows=True) is elsewhere
    assert not file_paths.elsewhere(path, here, windows=False)


@pytest.mark.parametrize(
    ("path", "windows", "local"),
    [
        pytest.param("/docs/a%20b.txt", False, "/docs/a%20b.txt", id="macos"),
        pytest.param("//docs/a.txt", False, "/docs/a.txt", id="macos-extra-slash"),
        pytest.param("a.txt", False, None, id="relative"),
        pytest.param(r"/C:\docs\a b.txt", True, "/C:/docs/a b.txt", id="windows"),
        pytest.param("/C:/docs/a.txt", True, "/C:/docs/a.txt", id="windows-slashes"),
        pytest.param("//host/share/a.txt", True, None, id="windows-share"),
        pytest.param(r"/\\host\share\a.txt", True, None, id="windows-share-as-word-writes-it"),
        pytest.param("/docs/a.txt", True, None, id="windows-no-drive"),
    ],
)
def test_a_file_url_names_a_file_on_this_computer(
    path: str, windows: bool, local: str | None
) -> None:
    assert file_paths.local_url_path(path, windows=windows) == local


@pytest.mark.parametrize(
    ("path", "windows", "root_relative"),
    [
        pytest.param("/docs/chart.png", False, True, id="linux"),
        pytest.param("/docs/chart.png", True, True, id="windows"),
        pytest.param("//host/chart.png", False, False, id="host"),
        pytest.param("/C:/docs/chart.png", True, False, id="windows-drive"),
        pytest.param(r"/\server\share\chart.png", True, False, id="windows-share"),
    ],
)
def test_a_path_from_a_root_that_it_does_not_name_is_root_relative(
    path: str, windows: bool, root_relative: bool
) -> None:
    assert file_paths.root_relative(path, windows=windows) is root_relative
