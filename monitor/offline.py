"""Deny network even when credentials are present. Fakes use injected transports."""
from contextlib import contextmanager, ExitStack
from unittest.mock import patch
from collections.abc import Generator
from typing import Never


@contextmanager
def no_network() -> Generator[None, None, None]:
    def denied(*args: object,**kwargs: object) -> Never:
        _ = args, kwargs
        raise AssertionError('network is forbidden in tests and dry-runs')
    with ExitStack() as stack:
        for name in ('socket.socket','socket.create_connection','urllib.request.urlopen','urllib.request.OpenerDirector.open'):
            _ = stack.enter_context(patch(name,side_effect=denied))
        yield
