"""What the tests share besides their fixtures (conftest.py)."""

import io

PASSWORD = "secret-123456"

#: A model every check of a UVL model takes.
MODEL = "features\n    Root\n        optional\n            Leaf\n"


def auth(token, **headers) -> dict:
    """The headers of a call with ``token``, and ``headers``."""
    return {"Authorization": f"Bearer {token}", **headers}


def uvl_file(content=MODEL, name="model.uvl"):
    """A model as a multipart file part."""
    return (io.BytesIO(content.encode()), name)


def serves_transfers(app) -> bool:
    """Whether ``app`` serves API v1's transfers: it has dataset_transfer,
    whose offers they are (DL-17)."""
    return "dataset_api.api_transfer_dataset_ownership" in app.view_functions
