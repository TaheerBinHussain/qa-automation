# Backend test suites (run from the project root).
PY := backend/.venv/bin/python

.PHONY: test fixtures
test:            ## unit + integration tests, plus the fast fixture-site subset
	cd backend && ../$(PY) -m pytest -q

fixtures:        ## full fixture-site suite: every local site with planted defects (several minutes)
	cd backend && ../$(PY) -m pytest -q -m fixture_sites tests/test_fixture_sites.py

backup:          ## dump the real database now to backups/ (the db-backup service also does this daily)
	mkdir -p backups && docker-compose exec -T postgres pg_dump -U qa -Fc qa > backups/qa-manual-$$(date +%Y%m%d-%H%M%S).dump && ls -la backups | tail -3

restore-help:    ## how to restore a backup into the real database
	@echo "Stop api/worker/scheduler, then:"
	@echo "  docker-compose exec -T postgres pg_restore -U qa -d qa --clean --if-exists < backups/<file>.dump"
