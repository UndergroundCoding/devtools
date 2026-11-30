# Shared targets for every project. A project Makefile sets its own variables and
# targets, then includes this file:
#
#   REVIEW_PORT  := 8095                    # port the review server listens on (see `sak ports`)
#   REVIEW_START := docker compose up -d    # starts it in the background
#   REVIEW_HTTPS := 1                       # optional: also expose https via tailscale serve
#
#   DEVTOOLS ?= $(HOME)/devtools
#   -include $(DEVTOOLS)/make/common.mk
#   $(DEVTOOLS)/make/common.mk:
#   	git clone -q --depth 1 --branch $(shell cat .devtools) https://github.com/UndergroundCoding/devtools $(DEVTOOLS)
#
# Document a target with `## text` after its colon; `make help` lists it.

SAK := $(DEVTOOLS)/bin/sak
.DEFAULT_GOAL := help

.PHONY: help lint fmt setup doctor review urls

help: ## list targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | sort -u | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

lint: ## lint + format check of every tracked file
	@$(SAK) lint --all

fmt: ## fix formatting and auto-fixable lint
	@$(SAK) lint --all --fix

setup: ## use the shared git hooks here and install the pinned tools
	@$(SAK) setup
	@$(SAK) doctor --install

doctor: ## check the pinned lint/format tools
	@$(SAK) doctor

review: ## start the app for dev review and print LAN + Tailscale URLs
	@test -n "$(REVIEW_PORT)" || { echo "set REVIEW_PORT in the Makefile"; exit 1; }
	$(REVIEW_START)
	@$(SAK) urls $(if $(REVIEW_HTTPS),--https) $(REVIEW_PORT)

urls: ## print the review URLs without starting anything
	@$(SAK) urls $(if $(REVIEW_HTTPS),--https) $(REVIEW_PORT)
