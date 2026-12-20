import difflib
import os
import re
from pathlib import Path

import pytest

from starlark_docstring_markdown.generate import MarkdownRenderer, crawl_modules


def test_every_link_has_a_target(tmp_path):
    """Every in-page link points at an id that the page defines."""
    pkg_dir = tmp_path / "test_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "helpers.star").write_text(
        '''"""Helpers."""

def run(name):
    """Run something."""

def _sleep(seconds):
    """Sleep."""

time = struct(sleep=_sleep)
"""Time utilities."""
'''
    )
    output_path = tmp_path / "out.md"

    MarkdownRenderer().render(crawl_modules(pkg_dir), output_path)
    content = output_path.read_text(encoding="utf8")

    links = set(re.findall(r"\]\(#([^)]+)\)", content))
    targets = set(re.findall(r'<span id="([^"]+)"></span>', content))

    # module, function and struct from the tables of contents
    assert len(links) == 3
    assert links <= targets


@pytest.fixture(scope="session")
def test_dir():
    """Get the directory containing the test files."""
    return os.path.dirname(os.path.abspath(__file__))


@pytest.fixture(scope="session")
def sample_package_dir(test_dir):
    """Get the path to the sample package."""
    return os.path.join(test_dir, "sample_package")


@pytest.fixture(scope="session")
def docs_file(test_dir):
    """Get the path to the documentation file."""
    return os.path.join(test_dir, "data/DOCUMENTATION.md")


@pytest.fixture(scope="session")
def generated_markdown(sample_package_dir):
    """Generate and load the documentation content."""
    # Creat a temporary file path
    import tempfile

    with tempfile.NamedTemporaryFile() as tmp_file:
        tmp_docs_file = Path(tmp_file.name)
        package = crawl_package(Path(sample_package_dir))
        renderer = MarkdownRenderer()
        renderer.render(package, tmp_docs_file)
        generated_markdown = tmp_docs_file.read_text(encoding="utf8")

    yield generated_markdown


def test_generated_markdown(generated_markdown, docs_file):
    """Compare generated markdown to expected content in data/DOCUMENTATION.md."""

    with open(docs_file, "r", encoding="utf8") as f:
        expected_content = f.read()

    if generated_markdown != expected_content:
        diff = list(
            difflib.ndiff(
                expected_content.splitlines(keepends=True),
                generated_markdown.splitlines(keepends=True),
            )
        )
        print("\n".join(diff))
        raise AssertionError("Generated markdown does not match expected content.")


def test_struct_parsing():
    """Test that struct definitions are parsed correctly."""
    import tempfile

    test_code = '''
def _time_sleep(seconds):
    """Sleep for specified seconds.

    Args:
        seconds: Number of seconds to sleep (can be float)

    Example:
        time.sleep(0.5)  # Sleep for 500ms
    """
    pass


time = struct(sleep=_time_sleep)
"""Time utilities for delays and timing operations.

Available methods:
    sleep(seconds): Pause execution for given seconds

Example:
    load("@tavern_helpers.star", "time")

    for i in range(0, 3):
        resp = run_stage("poll", continue_on_fail=True)
        if not resp.failed:
            break
        time.sleep(1)  # Wait 1 second before retry
"""
'''

    with tempfile.TemporaryDirectory() as tmpdir:
        pkg_dir = Path(tmpdir) / "test_pkg"
        pkg_dir.mkdir()
        (pkg_dir / "__init__.py").write_text(test_code)

        # Test with include_private=True to capture _time_sleep
        package = crawl_package(pkg_dir, include_private=True)

        assert len(package.modules) == 1
        module = package.modules[0]

        # Check that the struct is detected
        assert len(module.structs) == 1
        struct = module.structs[0]
        assert struct.name == "time"
        assert struct.docstring is not None
        assert "Time utilities" in struct.docstring.short_description

        # Check that the function is captured in the struct
        assert len(struct.functions) == 1
        func = struct.functions[0]
        assert func.name == "sleep"
        assert func.docstring is not None
        assert "Sleep for specified seconds" in func.docstring.short_description


def test_struct_rendering():
    """Test that struct definitions are rendered correctly in markdown."""
    import tempfile

    test_code = '''
def _time_sleep(seconds):
    """Sleep for specified seconds.

    Args:
        seconds: Number of seconds to sleep (can be float)
    """
    pass


time = struct(sleep=_time_sleep)
"""Time utilities for delays and timing operations."""
'''

    with tempfile.TemporaryDirectory() as tmpdir:
        pkg_dir = Path(tmpdir) / "test_pkg"
        pkg_dir.mkdir()
        (pkg_dir / "__init__.py").write_text(test_code)

        package = crawl_package(pkg_dir, include_private=True)
        renderer = MarkdownRenderer()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
            output_path = Path(f.name)

        try:
            renderer.render(package, output_path)
            content = output_path.read_text(encoding="utf8")

            # Check struct is rendered (underscores and dots are escaped in markdown)
            assert "### 🆂 test\\_pkg\\.time" in content
            assert "Time utilities for delays and timing operations" in content

            # Check struct methods section
            assert "**Methods:**" in content
            assert "sleep" in content

            # Check function signature uses the struct method name, not the original function name
            assert "def sleep(seconds):" in content
            assert "Sleep for specified seconds" in content
        finally:
            output_path.unlink(missing_ok=True)
