"""Proof that the platform generalises (Part 7): local fixture sites with planted defects and planted noise.

Every fixture must yield exactly its planted defects (none missed, zero false failures) and an acceptable verdict.
Fixtures designed to be untestable must end Blocked / No verdict. The full suite runs with `make fixtures`;
the fast subset (marked `fast`) runs with every `pytest`.
"""
import pytest

from tests.sites.harness import check, load_site, run_site, serve

FULL = ["store", "blog", "spa", "overlays", "webapp", "intl", "botwall", "shopapp", "apishop"]
FAST = ["store"]


def _run_args(mod, base):
    r = getattr(mod, "RUN", {})
    return r(base) if callable(r) else r


def _run(name):
    mod = load_site(name)
    with serve(mod.app) as base:
        run = run_site(base, before_execution=getattr(mod, "arm", None), **_run_args(mod, base))
    problems = check(run, mod.EXPECT)
    extra = getattr(mod, "extra_checks", None)
    if extra:
        problems += extra(run)
    assert not problems, "\n".join(problems) + "\n\n" + run.summary()


@pytest.mark.browser
@pytest.mark.parametrize("name", FAST)
def test_fixture_fast(name):
    _run(name)


@pytest.mark.browser
@pytest.mark.fixture_sites
@pytest.mark.parametrize("name", FULL)
def test_fixture_full(name):
    _run(name)
