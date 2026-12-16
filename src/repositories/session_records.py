from collections.abc import MutableMapping


class SessionRecords(MutableMapping):
    """세션 안에서는 원래 ID를 쓰고, 서버 저장소에서는 세션 ID와 함께 구분한다."""

    def __init__(self, records, session_id):
        self.records = records
        self.session_id = session_id

    def __getitem__(self, key):
        return self.records[self.session_id, key]

    def __setitem__(self, key, value):
        self.records[self.session_id, key] = value

    def __delitem__(self, key):
        del self.records[self.session_id, key]

    def __iter__(self):
        return (key for owner, key in self.records if owner == self.session_id)

    def __len__(self):
        return sum(1 for _ in self)


def total_records(records):
    return len(records.records) if isinstance(records, SessionRecords) else len(records)
