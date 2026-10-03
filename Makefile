# Backend test suites (run from the project root).
PY := backend/.venv/bin/python

.PHONY: test fixtures
test:            ## unit + integration tests, plus the fast fixture-site subset
	cd backend && ../$(PY) -m pytest -q

fixtures:        ## full fixture-site suite: every local site with planted defects (several minutes)
	cd backend && ../$(PY) -m pytest -q -m fixture_sites tests/test_fixture_sites.py
