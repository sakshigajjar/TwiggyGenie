"""Every provider must satisfy the interface it claims to.

Written after shipping a broken production agent. A refactor left
GeminiProvider.stream_complete calling a helper that did not exist, and all
424 tests passed — because every test drives a scripted fake and nothing
ever touched the real provider's code. Lint cannot see it either: the
attribute is resolved at runtime.

These import the real classes and check their shape. No network, no key.
"""

from __future__ import annotations

import inspect

import pytest

from app.agent.providers import GeminiProvider, GroqProvider, LLMProvider

PROVIDERS = [GeminiProvider, GroqProvider]


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.__name__)
def test_the_interface_is_satisfied(provider):
    for name in ("complete", "price_per_million", "supports_streaming", "stream_complete"):
        assert callable(getattr(provider, name, None)), f"{provider.__name__} is missing {name}"


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.__name__)
def test_every_helper_a_method_calls_actually_exists(provider):
    """The exact failure: `self._request(...)` resolved to nothing.

    Reads each method's source for `self.<name>` and asserts the attribute
    is defined somewhere on the class or its bases. Crude, and it would have
    caught the outage.
    """
    import re

    defined = {n for klass in provider.__mro__ for n in vars(klass)}
    for method_name, method in vars(provider).items():
        if not callable(method) or not hasattr(method, "__code__"):
            continue
        source = inspect.getsource(method)
        for attr in set(re.findall(r"self\.(_?[a-zA-Z][a-zA-Z0-9_]*)\(", source)):
            assert attr in defined, (
                f"{provider.__name__}.{method_name} calls self.{attr}(), "
                f"which is not defined on the class"
            )


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.__name__)
def test_price_is_a_real_pair(provider):
    """The eval cost column reads this. A free tier still reports what the
    system would cost to run."""
    prices = provider.price_per_million(provider.__new__(provider))
    assert len(prices) == 2
    assert all(isinstance(p, int | float) and p > 0 for p in prices), prices


def test_streaming_is_opt_in_at_the_interface():
    """A provider that has not implemented streaming must still work — the
    loop checks this flag before calling stream_complete."""
    assert LLMProvider.supports_streaming(object()) is False


@pytest.mark.parametrize("provider", PROVIDERS, ids=lambda p: p.__name__)
def test_a_streaming_provider_overrides_both_or_neither(provider):
    """Claiming support without implementing it is the worst combination:
    the loop would call the base method and silently never stream."""
    claims = provider.supports_streaming(provider.__new__(provider))
    overrides = provider.stream_complete is not LLMProvider.stream_complete
    assert claims == overrides, (
        f"{provider.__name__}: supports_streaming()={claims} but "
        f"stream_complete overridden={overrides}"
    )
