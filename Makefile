DEVTOOLS := $(CURDIR)
include make/common.mk

.PHONY: test
test: ## tests with the 100% coverage gate
	python3 -m pytest
