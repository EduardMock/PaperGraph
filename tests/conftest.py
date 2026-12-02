from pathlib import Path

import pytest

from papergraph.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "t.sqlite")
    yield c
    c.close()


@pytest.fixture
def mini_dir() -> Path:
    return Path(__file__).parent / "fixtures" / "mini"
