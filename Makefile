# KDNA Work — Development Makefile
# Usage: make setup / make dev / make test / make lint / make e2e / make build

.PHONY: setup dev dev-server dev-gui server test test-full e2e lint lint-gui lint-public lint-rust gui-test build clean

ROOT := $(shell pwd)
VENV := $(ROOT)/.venv
GUI := $(ROOT)/kdna-work/surfaces/gui

# Prefer repository-root .venv; fall back to python3 on PATH (e.g., CI venv).
PYTHON := $(shell [ -x $(VENV)/bin/python3 ] && echo $(VENV)/bin/python3 || echo python3)

# ─── Setup ─────────────────────────────────────────────────────────────────────
setup:
	bash scripts/setup_dev.sh

# ─── Local Development ─────────────────────────────────────────────────────────
dev: dev-server dev-gui

dev-server:
	mkdir -p $(HOME)/kdna-workspace
	$(VENV)/bin/kdna-work-server --cwd $(HOME)/kdna-workspace --port 8765

dev-gui:
	cd $(GUI) && npm run tauri dev

server:
	mkdir -p $(HOME)/kdna-workspace
	$(VENV)/bin/kdna-work-server --cwd $(HOME)/kdna-workspace --port 8765

# ─── Tests ─────────────────────────────────────────────────────────────────────
test:
	cd kdna-work && $(PYTHON) tests/test_kdna_tools.py
	cd kdna-work && $(PYTHON) tests/test_kdna_mcp.py
	cd kdna-work && $(PYTHON) tests/test_kdna_notes.py
	cd kdna-work && $(PYTHON) tests/test_kdna_signals.py
	$(PYTHON) scripts/check_neutrality.py
	$(PYTHON) scripts/run_python_gates.py

test-full:
	mkdir -p $(HOME)/kdna-workspace
	cd kdna-work && $(PYTHON) -m pytest tests/ -q

e2e:
	@for f in e2e-workspace/verify_*.py; do \
		case "$$f" in \
			*browser_run_live*) echo "── $$f ── (skipped: opt-in live smoke, run with CF_API_TOKEN + CF_BROWSER_RUN_ACCOUNT)"; continue;; \
			*b7_research_live*) echo "── $$f ── (skipped: opt-in live web-search smoke, run with LIVE_WEB=1)"; continue;; \
		esac; \
		echo "── $$f ──"; \
		$(PYTHON) "$$f" || exit 1; \
	done
	@echo "✓ All e2e checks passed"

# ─── Lint & Contract Gates ─────────────────────────────────────────────────────
lint:
	cd kdna-work && $(PYTHON) -m ruff check coworker tests bench ../scripts ../e2e-workspace ../sdk
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/kdna.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/kdna_notes.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/kdna_core.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/kdna_activation.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_mcp.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_draft.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_creation_studio.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_studio_vault.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_studio_corpus.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_studio_graph.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_studio_sandbox.py
	cd kdna-work && $(PYTHON) -m py_compile bench/kdna_creation_benchmark/run_layer1_deterministic.py
	cd kdna-work && $(PYTHON) -m py_compile bench/kdna_creation_benchmark/run_layer2_blind_eval.py
	cd kdna-work && $(PYTHON) -m py_compile bench/kdna_creation_benchmark/run_layer3_interview_discipline.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/creation_studio_routes.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_signals.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/kdna_injection.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/ollama_setup.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/kdna_library.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/kdna_packs.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/goals/core.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/goals/tools.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/perception.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/feedback/schema.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/feedback/conflict.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/feedback/classify.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/feedback/diff.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/feedback/land.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/feedback/inbox.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/goal_routes.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/providers/ollama_provider.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/kdna_routes.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/local_setup_routes.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/library_routes.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/app.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/run.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/server/attach.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/state_owner.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/service/cli.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/service/discovery.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/service/launchd.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/employees/models.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/employees/store.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/employees/cli.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/inbox_transport.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/devices.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/mobile_relay.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/transports/base.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/transports/slack.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/agent.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/web/browser_run.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/web/fetch.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/memory/bounded.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/skills/ledger.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/skills/curator.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/skills/proposals.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/growth/reflector.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/home/cli.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/connectors/channels.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/protected_paths.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/tools/local_tier.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/models.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/store.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/roster.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/service.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/session.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/cli.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/rolepack.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/browser/session.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/browser/cdp.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/approval/ladder.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/projects/worktree.py
	cd kdna-work && $(PYTHON) -m py_compile coworker/satellites/permission_envelope.py
	$(PYTHON) -m py_compile e2e-workspace/verify_local_tier.py
	$(PYTHON) -m py_compile e2e-workspace/verify_project_object_model.py
	$(PYTHON) -m py_compile e2e-workspace/verify_resident_matching.py
	$(PYTHON) -m py_compile e2e-workspace/verify_session_contract.py
	$(PYTHON) -m py_compile e2e-workspace/verify_shared_browser.py
	$(PYTHON) -m py_compile e2e-workspace/verify_approval_ladder.py
	$(PYTHON) -m py_compile e2e-workspace/verify_task_worktree_isolation.py
	$(PYTHON) -m py_compile e2e-workspace/verify_role_pack.py
	$(PYTHON) -m py_compile scripts/check_session_contract.py
	$(PYTHON) -m py_compile sdk/python/kdna_session_client.py
	$(PYTHON) -m py_compile sdk/python/example_session.py
	$(PYTHON) scripts/check_project_contract.py
	$(PYTHON) scripts/check_payload_generations.py
	$(PYTHON) scripts/check_prompt_invariants.py
	$(PYTHON) scripts/check_declared_consumers.py
	$(PYTHON) scripts/check_credential_rules.py
	$(PYTHON) scripts/check_session_contract.py
	$(PYTHON) scripts/check_i18n.py
	$(PYTHON) scripts/check_native_pins.py
	$(PYTHON) scripts/check_upstream_drift.py
	# scripts/check_engine_tests_sweep.py and scripts/check_declaration_surface_migration.py
	# run via scripts/run_python_gates.py in `make test` to avoid duplicating full pytest sweeps here.
	@echo "✓ Python syntax & contract gates passed"

lint-gui:
	node scripts/check_reader_core_sync.mjs
	cd $(GUI) && npx tsc --noEmit
	cd $(GUI) && npm run contract:check
	cd $(GUI) && npm run ui:check:structure

lint-public:
	$(PYTHON) scripts/check_public_surface.py

lint-rust:
	cargo test --manifest-path kdna-work/stt/Cargo.toml
	cargo test --manifest-path kdna-work/surfaces/gui/src-tauri/Cargo.toml

gui-test:
	$(PYTHON) scripts/check_gui_tests.py $(ARGS)

# ─── Build ─────────────────────────────────────────────────────────────────────
build:
	bash scripts/build_dmg.sh

# ─── Clean ─────────────────────────────────────────────────────────────────────
clean:
	rm -rf .venv .build dist
	rm -rf kdna-work/surfaces/gui/dist
	rm -rf kdna-work/surfaces/gui/node_modules
	rm -rf kdna-work/surfaces/gui/src-tauri/target
	rm -rf kdna-work/stt/target
	find kdna-work -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	@echo "✓ Clean complete"
