# AWS DevOps Agent, customer starter. The product itself is not in this
# repository: VERSION pins a release, and every target below runs that release
# (downloaded into .release/, checksum verified) with this repository's
# project.env.
SHELL   := /bin/bash
RELEASE := .release
PY      := python3

.DEFAULT_GOAL := help

help: ## Show targets
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

fetch: ## Download the release pinned in VERSION into .release/ and check its sha256
	$(PY) scripts/release.py fetch --dest $(RELEASE)

project.env: ## Create project.env from the release's documented example
	@$(MAKE) --no-print-directory fetch
	@if [ -f project.env ]; then echo "project.env already exists"; else cp $(RELEASE)/project.env.example project.env && echo "created project.env: fill it in, then run make config"; fi

pull-env: ## Download project.env from the PROJECT_ENV repository variable (when it is not committed)
	@if [ -f project.env ]; then echo "project.env already exists: delete it first to download the variable"; exit 1; fi
	gh variable get PROJECT_ENV > project.env.tmp || { rm -f project.env.tmp; echo "project.env could not be downloaded; the line above says why. Not signed in, or no access: run gh auth login. No variable PROJECT_ENV: the file may be committed on another branch (git switch), or the repository is public. A public repository keeps it in a secret, which cannot be downloaded: copy the file from the computer that has it."; exit 1; }
	mv project.env.tmp project.env
	@echo "downloaded project.env from the PROJECT_ENV variable"

# The release's own targets, run with this repository's project.env.
config: fetch ## Validate project.env
	$(MAKE) -C $(RELEASE) config

bootstrap: fetch ## AWS administrator, once per environment and when a release says so
	$(MAKE) -C $(RELEASE) bootstrap

github-setup: fetch ## Connect this repository's GitHub Actions to the OIDC roles (gh CLI)
	REQUIRED_CHECK="Verify release" $(MAKE) -C $(RELEASE) github-setup

plan: fetch ## Plan the main stack
	$(MAKE) -C $(RELEASE) plan

deploy: fetch ## Plan and apply the main stack (normally done by the deploy workflow)
	$(MAKE) -C $(RELEASE) deploy

smoke-test: fetch ## Fire the test alarm and check an investigation starts
	$(MAKE) -C $(RELEASE) smoke-test

destroy: fetch ## Delete the main stack (keeps the bootstrap stack)
	$(MAKE) -C $(RELEASE) destroy

upgrade-check: ## Show whether a newer release exists (the upgrade workflow opens the PR)
	$(PY) scripts/release.py check --out .upgrade

.PHONY: help fetch pull-env config bootstrap github-setup plan deploy smoke-test destroy upgrade-check
