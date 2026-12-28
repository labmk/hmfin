"""The three refusals the API answers with (hmkit contract/spec.md §5): 404, 400 and 409.

A refusal a person can reach from a form also carries `key` and `kw`: the page says it in the
reader's language through `t(key, **kw)` (hmfin/i18n/), while the API keeps the English text, which
is what the contract and its callers read. Why both: the same check serves the form and the API.
"""


class Said(str):
    """English text that also knows its string-table key, for a message built before it is raised."""

    def __new__(cls, text: str, key: str, **kw):
        s = super().__new__(cls, text)
        s.key, s.kw = key, kw
        return s


class _Refusal(Exception):
    def __init__(self, msg="", key: str | None = None, **kw):
        super().__init__(msg)
        self.key = key or getattr(msg, "key", None)
        self.kw = kw or getattr(msg, "kw", {})


class NotFound(_Refusal):
    pass


class Invalid(_Refusal):
    pass


class Conflict(_Refusal):
    pass
