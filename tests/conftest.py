"""Keep the mutable release demo and third-party runtime logs outside the checkout."""
import sys
from contextlib import chdir
from tempfile import TemporaryDirectory

import pytest


# openJiuwen opens relative log files when test modules first import it.
# Keep collection isolated too, before the session fixture takes effect.
_log_dir = TemporaryDirectory(prefix="ab_collect_", ignore_cleanup_errors=True)


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    if isinstance(collector, pytest.Module):
        with chdir(_log_dir.name):
            return (yield)
    return (yield)


@pytest.fixture(scope="session", autouse=True)
def isolated_demo(tmp_path_factory):
    from examples.release_repo import bootstrap

    root = tmp_path_factory.mktemp("runtime")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bootstrap, "LOCAL_ROOT", root / "release")
        patch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        patch.setattr(sys, "dont_write_bytecode", True)
        patch.chdir(root)
        yield
