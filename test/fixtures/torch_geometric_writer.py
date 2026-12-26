import pytest

from biocypher.output.write.graph._pyg import _PygWriter


@pytest.fixture(scope="function")
def bw_pyg(translator, deduplicator, tmp_path):
    bw_pyg = _PygWriter(
        translator=translator,
        deduplicator=deduplicator,
        output_directory=tmp_path,
    )

    yield bw_pyg
