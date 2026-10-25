"""The model a call of API v1 sends, checked before anything is written.

On a hub with the UVL layer (takes_uvl), the upload takes a UVL model, as
uvlhub's always has. A model sent with a token is checked here,
synchronously, before the draft exists or a version is published: a new
version mints a permanent identifier, so what does not parse is refused at
the door. The check is uvl's (its FlamapyService). The flamapyIDE's session
upload is not checked here, as it never was: the IDE checks its own models.

On a hub without it, the upload takes a file of any kind the hub takes, and
hubfile's ingest checks it as it checks every file that comes in
(dataset's creation.file_draft).
"""

import os
import shutil
import tempfile

from werkzeug.utils import secure_filename

from splent_io.splent_feature_dataset.stacked import optional
from splent_io.splent_feature_dataset.uvl import is_uvl

#: The largest model a call takes. flamapy parses slowly and with heavy
#: memory amplification, so an oversized model is refused before it.
UVL_MAX_BYTES = 1 * 1024 * 1024

TOO_LARGE = "UVL file too large (max 1 MB)."
NOT_UTF8 = "UVL file must be UTF-8 encoded."


def takes_uvl() -> bool:
    """Whether the hub has the UVL layer: uvl registers FlamapyService."""
    return optional("FlamapyService") is not None


def check_uvl(uvl_content: str, filename: str | None) -> str | None:
    """None when the model parses, or what is wrong with it for a person.
    The content is staged in a temporary file, as check_uvl reads paths."""
    safe_name = (
        secure_filename(os.path.basename(filename or "model.uvl")) or "model.uvl"
    )
    if not is_uvl(safe_name):
        safe_name = f"{safe_name}.uvl"

    check_dir = tempfile.mkdtemp(prefix="uvl_check_")
    try:
        check_path = os.path.join(check_dir, safe_name)
        with open(check_path, "w", encoding="utf-8", newline="\n") as check_file:
            check_file.write(uvl_content or "")
        flamapy_service = optional("FlamapyService")
        if flamapy_service is None:
            return None
        result, status_code = flamapy_service.check_uvl(check_path)
        if status_code == 200:
            return None
        errors = result.get("errors") or [result.get("error") or "Invalid UVL model."]
        return " ".join(errors)
    finally:
        shutil.rmtree(check_dir, ignore_errors=True)
