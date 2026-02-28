# Use venv binaries directly so recipes run with the virtualenv without relying on
# "source .venv/bin/activate" (which does not persist across Make recipe lines).
VENV_PYTHON := .venv/bin/python
VENV_CELERY := .venv/bin/celery
VENV_COVERAGE := .venv/bin/coverage
MANAGE := $(VENV_PYTHON) manage.py

.PHONY: dev worker test test-payments test-bookings coverage migrate makemigrations check seed-demo

dev:
	$(MANAGE) runserver

worker:
	$(VENV_CELERY) -A vrcrides worker -l info --without-heartbeat --pool=solo

test:
	$(MANAGE) test

test-payments:
	$(MANAGE) test payments

test-bookings:
	$(MANAGE) test bookings

coverage:
	$(VENV_COVERAGE) run --source='.' manage.py test && $(VENV_COVERAGE) report -m && $(VENV_COVERAGE) xml

migrate:
	$(MANAGE) migrate

makemigrations:
	$(MANAGE) makemigrations

check:
	$(MANAGE) check

seed-demo:
	$(MANAGE) seed_demo_data
