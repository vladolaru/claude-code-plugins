"""Fixtures every `/pr-test` suite shares."""

import pytest

from review.run_paths import SCRATCH_SUBDIR


@pytest.fixture
def run_dir(tmp_path):
    """A runtime run's directory with the drafts' directory in it, empty."""
    directory = tmp_path / "run"
    (directory / SCRATCH_SUBDIR).mkdir(parents=True)
    return directory
