"""Failures that mean a response is not a usable feed or JSON document."""


class SourceUnavailable(Exception):
    """The feed host did not answer. The adapter stays enabled."""


class NotAFeed(Exception):
    def __init__(self, adapter_id: str, url: str, reason: str) -> None:
        super().__init__(f"{adapter_id} {url}: {reason}")
        self.adapter_id = adapter_id
        self.url = url
        self.reason = reason
