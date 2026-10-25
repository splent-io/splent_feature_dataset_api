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
