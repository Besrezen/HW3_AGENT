PYTHON ?= python3
CONFIG ?= baseline
CONCURRENCY ?= 4
SUITE ?= all
FLAGS ?=
.PHONY: init up down health seed test eval load clean switch rebuild demo rollout

init down health seed test clean rebuild demo rollout:
	$(PYTHON) run.py $@

up:
	$(PYTHON) run.py up

switch:
	$(PYTHON) run.py switch --config $(CONFIG)

eval:
	$(PYTHON) run.py eval --config $(CONFIG) --suite $(SUITE) $(FLAGS)

load:
	$(PYTHON) run.py load --config $(CONFIG) --concurrency $(CONCURRENCY) $(FLAGS)
