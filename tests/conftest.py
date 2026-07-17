import pytest

from src.store import db as dbmod
from src.store.seed import seed_if_empty


@pytest.fixture
def store(tmp_path):
    """Fresh seeded file DB per test (file, not :memory:, so threads share it)."""
    path = str(tmp_path / "test-store.db")
    dbmod.configure(path)
    seed_if_empty(dbmod.get_db())
    yield dbmod.get_db()
    dbmod.configure(None)


def product_id(conn, display_name):
    """Look up by display name, e.g. 'Amul Butter' matches brand 'Amul' + name 'Butter'."""
    row = conn.execute(
        "SELECT id FROM products WHERE TRIM(IFNULL(brand,'') || ' ' || name) LIKE ?",
        (f"%{display_name}%",),
    ).fetchone()
    assert row, f"no seeded product matching {display_name!r}"
    return row["id"]
