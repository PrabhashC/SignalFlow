from typing import Protocol


class TransientCRMError(Exception):
    pass


class PermanentCRMError(Exception):
    pass


class CRMClient(Protocol):
    def execute(self, action_key: str, kind: str, payload: dict) -> str:
        """Return stable external ID; repeating the action key must be safe."""
        ...
