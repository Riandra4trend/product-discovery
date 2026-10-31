import shutil
from pathlib import Path

import pytest

from paperlane.bootstrap import LiveCatalog
from paperlane.catalog import Catalog
from paperlane.store import CatalogStore
from tests.factories import SITE_V1, ingest


@pytest.fixture(scope="session")
def v1_store(tmp_path_factory: pytest.TempPathFactory) -> CatalogStore:
    store = CatalogStore(tmp_path_factory.mktemp("catalog") / "catalog.db")
    ingest(SITE_V1, store)
    return store


@pytest.fixture(scope="session")
def catalog(v1_store: CatalogStore) -> Catalog:
    return LiveCatalog(v1_store)()


@pytest.fixture
def site_copy(tmp_path: Path) -> Path:
    """A disposable copy of the v1 site to edit into 'the updated site'."""
    target = tmp_path / "site" / "paperlane"
    shutil.copytree(SITE_V1, target)
    return target
