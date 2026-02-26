PYTHON := python3
MANAGE := $(PYTHON) manage.py
VENV_ACTIVATE := source .venv/bin/activate

.PHONY: dev worker test test-payments test-bookings coverage migrate makemigrations check seed-demo

dev:
	$(VENV_ACTIVATE) && $(MANAGE) runserver

worker:
	$(VENV_ACTIVATE) && celery -A vrcrides worker -l info --without-heartbeat --pool=solo

test:
	$(VENV_ACTIVATE) && $(MANAGE) test

test-payments:
	$(VENV_ACTIVATE) && $(MANAGE) test payments

test-bookings:
	$(VENV_ACTIVATE) && $(MANAGE) test bookings

coverage:
	$(VENV_ACTIVATE) && coverage run --source='.' manage.py test && coverage report -m && coverage xml

migrate:
	$(VENV_ACTIVATE) && $(MANAGE) migrate

makemigrations:
	$(VENV_ACTIVATE) && $(MANAGE) makemigrations

check:
	$(VENV_ACTIVATE) && $(MANAGE) check

seed-demo:
	$(VENV_ACTIVATE) && $(MANAGE) seed_demo_data
