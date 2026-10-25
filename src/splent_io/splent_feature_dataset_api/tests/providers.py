"""dataset's provider and reviewer of its tests, for these: a publication
provider whose records live in memory, which tells what it was asked and
fails where a test says, and a publication reviewer (PB-8), FakeReviewer,
that trusts and lets review the accounts a test names. A copy, since a
feature's tests are not part of the package it releases.

    def test_something(provider):
        provider.fail["publish"] = ProviderUnavailable("down")
        ...
        assert [call[0] for call in provider.calls] == ["create", "upload", "publish"]

The ``provider`` fixture (conftest.py) registers it in the test app as
"fake", the default provider, and puts the app's providers back when the
test ends. Its identifiers are DOIs of the test prefix, 10.5072.
"""

import zipfile

from splent_io.splent_feature_dataset.policy import PublicationReviewer
from splent_io.splent_feature_dataset.publication import (
    DOI,
    DepositionProvider,
    Record,
)


class FakeProvider(DepositionProvider):
    name = "fake"
    label = "Fake"
    pid_scheme = DOI

    #: record id -> {"published", "deposit", "files", "version_of"}
    records: dict = {}
    #: (method, *arguments) of every call, in order.
    calls: list = []
    #: method -> the exception it raises (once, unless sticky).
    fail: dict = {}
    #: The methods whose failure repeats on every call.
    sticky: set = set()
    #: What publish answers: the record, unless a test says None (an answer
    #: that could not be read, so the caller asks fetch_record).
    publish_answers_pid = True
    configured = True
    #: The id of the next record: never one a deleted record had.
    next_id = 1000

    @classmethod
    def reset(cls):
        cls.next_id = 1000
        cls.records = {}
        cls.calls = []
        cls.fail = {}
        cls.sticky = set()
        cls.publish_answers_pid = True
        cls.configured = True

    @classmethod
    def names(cls) -> list[str]:
        return [call[0] for call in cls.calls]

    def _call(self, method, *arguments):
        type(self).calls.append((method, *arguments))
        error = (
            type(self).fail.get(method)
            if method in type(self).sticky
            else type(self).fail.pop(method, None)
        )
        if error is not None:
            raise error

    @classmethod
    def _new_id(cls) -> str:
        cls.next_id += 1
        return str(cls.next_id - 1)

    @staticmethod
    def pid_of(record_id) -> str:
        return f"10.5072/fake.{record_id}"

    def is_configured(self) -> bool:
        return type(self).configured

    def create(self, deposit):
        self._call("create", deposit)
        record_id = self._new_id()
        type(self).records[record_id] = {
            "published": False,
            "deposit": deposit,
            "files": None,
            "version_of": None,
        }
        return record_id

    def new_version(self, record_id, deposit):
        self._call("new_version", record_id, deposit)
        draft = self._new_id()
        type(self).records[draft] = {
            "published": False,
            "deposit": deposit,
            "files": None,
            "version_of": record_id,
        }
        return draft

    def upload(self, record_id, package):
        self._call("upload", record_id, package)
        with zipfile.ZipFile(package.path) as archive:
            type(self).records[record_id]["files"] = archive.namelist()

    def publish(self, record_id):
        self._call("publish", record_id)
        type(self).records[record_id]["published"] = True
        if not type(self).publish_answers_pid:
            return Record(record_id=record_id, published=True, pid_scheme=DOI)
        return self._record(record_id)

    def _record(self, record_id):
        record = type(self).records.get(record_id) or {}
        published = bool(record.get("published"))
        root = record_id
        while (type(self).records.get(root) or {}).get("version_of"):
            root = type(self).records[root]["version_of"]
        return Record(
            record_id=record_id,
            published=published,
            pid=self.pid_of(record_id) if published else None,
            pid_scheme=DOI,
            concept_pid=f"10.5072/fake.concept.{root}" if published else None,
        )

    def fetch_record(self, record_id):
        self._call("fetch_record", record_id)
        return self._record(record_id)

    def delete_unpublished(self, record_id):
        self._call("delete_unpublished", record_id)
        record = type(self).records.get(record_id)
        if record and record["published"]:
            raise AssertionError(f"record {record_id} is published: never deleted")
        type(self).records.pop(record_id, None)

    def discard(self, record_id):
        self._call("discard", record_id)

    def update_metadata(self, record_id, deposit):
        self._call("update_metadata", record_id, deposit)
        type(self).records.setdefault(record_id, {"published": True})["deposit"] = (
            deposit
        )

    def record_url(self, record_id):
        return f"https://fake.example/records/{record_id}"

    def deposition_id(self, record_id):
        return int(record_id) if str(record_id).isdigit() else None


class FakeReviewer(PublicationReviewer):
    """The ``reviewer`` fixture's (conftest.py): it trusts the accounts in
    ``trusted`` and lets the ones in ``reviewers`` review, by id."""

    name = "fake"

    trusted: set = set()
    reviewers: set = set()

    @classmethod
    def reset(cls):
        cls.trusted = set()
        cls.reviewers = set()

    def is_trusted(self, user) -> bool:
        return getattr(user, "id", None) in type(self).trusted

    def may_review(self, user) -> bool:
        return getattr(user, "id", None) in type(self).reviewers
