# Targets that need the source tree; included by the Makefile.

test: $(STAMP) ## Unit tests, Terraform format/validate and Terraform mock tests (no AWS needed)
	$(PY) -m pytest -q
	terraform fmt -check -recursive terraform
	scripts/build_lambda.sh
	@# Separate data dir: tests never touch a real backend configured by deploy/bootstrap.
	@for stack in main bootstrap; do \
	  echo "terraform $$stack: init, validate, test"; \
	  TF_DATA_DIR=.terraform-test terraform -chdir=terraform/$$stack init -backend=false -input=false >/dev/null && \
	  TF_DATA_DIR=.terraform-test terraform -chdir=terraform/$$stack validate && \
	  TF_DATA_DIR=.terraform-test terraform -chdir=terraform/$$stack test || exit 1; \
	done
	@if command -v tflint >/dev/null; then cd terraform/main && TF_DATA_DIR=.terraform-test tflint --init >/dev/null && TF_DATA_DIR=.terraform-test tflint; else echo "tflint not installed, skipped"; fi

test-browser: $(STAMP) ## The crew room in a real browser (needs Google Chrome)
	@if command -v uv >/dev/null; then uv pip install -q --python $(PY) -r requirements-browser.txt; else $(PY) -m pip install -q -r requirements-browser.txt; fi
	$(PY) -m pytest -q tests/browser

crew-dev: $(STAMP) ## Run the crew room locally against a simulated AWS (http://localhost:8787)
	$(PY) scripts/crew_dev.py

.PHONY: test test-browser crew-dev
