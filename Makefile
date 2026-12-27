# =============================================================================
# Sage-is-AI CI/CD Framework
# =============================================================================
# This Makefile is the project's Continuous Integration and Continuous
# Deployment (CI/CD) system. It is provider-agnostic — no GitHub Actions,
# no GitLab CI, no vendor lock-in.
#
# Runs on: Linux, macOS, Windows (WSL)
# Requires: make, bash, git, docker (podman with CONTAINER_RUNTIME=podman)
#
# Quick start:
#   make install_dev    — install dev/security tools
#   make scan           — run all security scans
#   make lint           — run all linters
#   make it_build       — build container image
#   make scan_container — scan built image for vulnerabilities
#   make it_run         — run the container
#   make help           — list all targets
# =============================================================================

# Load canonical distribution facts. The file is tracked here and copied to the sibling repos; see the distribution.env section at the foot of this file. Fresh clones run `make distribution_sync` to establish it.
-include distribution.env
export

# Load environment variables from .env if it exists.
# Loaded AFTER distribution.env so per-machine .env values can override
# canonical defaults.
ifneq (,$(wildcard ./.env))
    include .env
    export
endif

# A secret in .env is a real value or a vault stub, `KEY=bw:ITEM[/FIELD]`.
# Containers get secrets by name (`-e NAME`), never by value, so no command
# line shows one. With a stub in .env the run goes through `sage-secret`,
# which resolves each stub into docker's environment; real values pass through.
# Recursive on purpose: a missing sage-secret fails the run, not `make help`.
VAULT_REFS := $(shell sed -n "s/^\([A-Za-z_][A-Za-z0-9_]*\)=[\"']\{0,1\}bw:.*/\1/p" .env 2>/dev/null)
VAULT = $(PARSE_BY_SHELL) $(if $(VAULT_REFS),$(if $(shell command -v sage-secret),sage-secret run --env .env --,$(error .env holds vault stubs ($(VAULT_REFS)): brew install sage-is/apps/sage-secret, or put the real values in .env)),)
# The bare `export` above would expand VAULT for every recipe's environment, so a
# machine without sage-secret could build nothing. Only the run targets expand it.
unexport VAULT PARSE_BY_SHELL VAULT_REFS
# Make exports a quoted .env value with its quotes. The old `-e NAME=$(NAME)`
# had the shell parse the value; `eval` keeps that parse for the names that
# used it, so a quoted WEBUI_SECRET_KEY stays the same key.
PARSE_BY_SHELL = $(foreach v,WEBUI_SECRET_KEY TRY_SAGE_LLM_API_URL TRY_SAGE_LLM_API_KEY,[ -z "$${$(v)+x}" ] || eval "export $(v)=$$$(v)";)

# docker, unless CONTAINER_RUNTIME names another. Podman used to win whenever it
# was installed, which split images and volumes across two engines.
CONTAINER_RUNTIME ?= docker

# Preflights (scripts/gates/docker-preflight.sh). linux/amd64 work stops on a
# krunkit VM and names the build VM; BuildKit builds need the buildx plugin.
AMD64_PREFLIGHT = @scripts/gates/docker-preflight.sh amd64 "make $(or $(MAKECMDGOALS),$@)"
BUILDX_PREFLIGHT = @scripts/gates/docker-preflight.sh buildx

# Docker on Colima shares only $HOME with its VM: a bind mount from /tmp or
# /var/folders arrives as an empty folder, silently (the DB smoke tests then
# migrate a blank database and pass). macOS mktemp ignores TMPDIR, so folders
# that get mounted name this root explicitly (scripts: lib/mount-tmp.sh).
export AI_UI_TMP := $(HOME)/.cache/ai-ui/tmp
$(shell mkdir -p $(AI_UI_TMP))

# The local Sprig registry keeps its blobs in a folder, not a volume, so Colima
# and Docker Desktop share one copy: `sage-runtime use` never has to move it.
# Databases stay in volumes (see the 2026-10-06 decision in TODO.md).
export SPRIG_REGISTRY_DATA ?= $(HOME)/SageData/sprig-registry

# Cross-platform "build complete" chime.
# macOS: plays the system Glass sound. Linux/WSL/Windows: silent no-op.
# Resolved once at parse time so per-site call sites stay one line.
NOTIFY_DONE := $(shell command -v afplay >/dev/null 2>&1 && echo "afplay /System/Library/Sounds/Glass.aiff" || echo "true")

# Derive org/repo from git remote (e.g. git@github.com:Sage-is/AI-UI.git -> sage-is/ai-ui)
GIT_REPO_SLUG := $(shell git remote get-url origin 2>/dev/null | sed -E 's|\.git$$||; s|.*[:/]([^/]+/[^/]+)$$|\1|' | tr '[:upper:]' '[:lower:]')

# Configuration variables with defaults (override with .env file)
# Variables using ?= are only set if not already defined — so any value in
# .env (loaded above) takes priority.  This lets existing installs keep their
# current VOLUME_DATA (e.g. "sage-open-webui:/app/backend/data") while fresh
# installs get the new default.
IMAGE_NAME ?= $(GIT_REPO_SLUG)
# REGISTRY is the ONE knob for where the app image AND the Sprig™ catalog publish.
# Default ghcr.io/sage-is (current public home). Point it at the in-house
# registry later — `make ship REGISTRY=sprigs.sage.is/sage-is` (sage-branded
# name; the metal may be the CapRover cluster) — and nothing else changes:
# sha256 pins guarantee the same bytes from any host.
REGISTRY ?= ghcr.io/sage-is
# Image repo derives from REGISTRY so the image and catalog track the same host.
# notdir(sage-is/ai-ui)=ai-ui, so the default stays byte-identical to the old
# `ghcr.io/$(GIT_REPO_SLUG)`.
GHCR_IMAGE_NAME ?= $(REGISTRY)/$(notdir $(GIT_REPO_SLUG))
# Host architectures the catalog builds for. Both by default (all platforms).
ARCHES ?= arm64 amd64
GIT_TAG := $(shell git tag -l 'v[0-9]*' --sort=-v:refname | sed 's/^v//' | head -n 1)

# Release version detection. Prefers release/X.Y.Z or hotfix/X.Y.Z branch name
# so that `make it_build` on a release branch tags the *new* version, not the
# *previous* one. Falls back to GIT_TAG so off-release-branch behavior is
# unchanged.
RELEASE_VERSION := $(shell git rev-parse --abbrev-ref HEAD 2>/dev/null | awk '/^(release|hotfix)\// { sub(/^(release|hotfix)\//, ""); print }')
ifeq ($(RELEASE_VERSION),)
    RELEASE_VERSION := $(GIT_TAG)
endif

# Precedence: release/hotfix branch version, else the newest git tag, else latest.
#
# SERVER_TAG used to sit in this chain and it never once fired. Line 71 collapses
# RELEASE_VERSION to GIT_TAG, so the third arm was unreachable in any repo holding
# a single v* tag — it documented a precedence that could not happen, which is
# worse than documenting none. Deleted rather than reordered.
#
# SERVER_TAG is NOT a fallback for IMAGE_TAG, and the two must never be compared.
# They answer a different question: IMAGE_TAG is what is being built, SERVER_TAG is what is published.
# an image, which is exactly the window 3.1.0 spent five attempts inside.
# _pin_server_tag is its only writer, and it writes only after a verified push.
IMAGE_TAG := $(if $(RELEASE_VERSION),$(RELEASE_VERSION),latest)
GIT_BRANCH := $(shell git rev-parse --abbrev-ref HEAD)
ifeq ($(GIT_BRANCH),HEAD)
    GIT_BRANCH := $(shell git describe --tags --exact-match --match 'v[0-9]*' 2>/dev/null || git rev-parse --short HEAD)
endif
SAFE_GIT_BRANCH := $(subst /,-,$(GIT_BRANCH))
SAFE_GIT_BRANCH := $(shell echo $(SAFE_GIT_BRANCH) | tr '[:upper:]' '[:lower:]')
# OCI image provenance labels (org.opencontainers.image.*). Applied to every
# build target below so `docker inspect` + CapRover's deploy-history git-hash
# column show source + version + creation provenance. Without these, image-pull
# deploys display `n/a` in CapRover's hash column.
# The revision is split out so a release build can stamp the TAG's commit
# instead of whatever HEAD the working tree happens to be on.
OCI_REVISION := $(shell git rev-parse HEAD)
OCI_LABELS_BASE := --label org.opencontainers.image.source=https://github.com/Sage-is/AI-UI \
              --label org.opencontainers.image.version=$(IMAGE_TAG) \
              --label org.opencontainers.image.created=$(shell date -u +%Y-%m-%dT%H:%M:%SZ) \
              --label org.opencontainers.image.title=Sage.is-AI-UI \
              --label org.opencontainers.image.licenses=AGPL-3.0-or-later
OCI_LABELS := --label org.opencontainers.image.revision=$(OCI_REVISION) $(OCI_LABELS_BASE)
CONTAINER_NAME ?= $(shell echo $(GIT_REPO_SLUG) | tr '/' '-')
# Loopback by default: a dev run carries a seeded admin and real keys, and a
# bare `8080:8080` publishes it to every network this machine is on. Set
# PORT_MAPPING=8080:8080 on purpose to share it.
PORT_MAPPING ?= 127.0.0.1:8080:8080
# Host-side port from PORT_MAPPING (`[IP:]HOST:CONTAINER` → HOST, the field
# before the last). Reference this in help text and curl URLs so they track
# when PORT_MAPPING is overridden.
LOCAL_PORT := $(word $(words $(wordlist 2,9,$(subst :, ,$(PORT_MAPPING)))),$(subst :, ,$(PORT_MAPPING)))
# Default volume comes from distribution.env (VOLUME + DATA_MOUNT). Fresh
# installs land on `sage-ai-data:/app/backend/data`; existing installs with
# a `.env` override keep their old volume name via the ?= precedence.
VOLUME_DATA ?= $(or $(VOLUME),sage-ai-data):$(or $(DATA_MOUNT),/app/backend/data)
ENV_FILE := $$(pwd)/.env:/app/.env
FRONTEND_SRC := $$(pwd)/app/src/:/app/src/
STATIC_SRC := $$(pwd)/app/static/:/app/static/
# The backend tree, for the same reason app/src is mounted: dev.sh already
# runs uvicorn with --reload, so without this a one-line change to a
# server-rendered page costs a full image build.
#
# TWO ASSIGNMENTS, and the second wins. The first mounts only the Python
# package, which keeps the mount clear of the data volume at /app/backend/data.
# The second mounts all of app/backend, and that is the one that runs. Pick one.
BACKEND_SRC := $$(pwd)/app/backend/sage_is_ai/:/app/backend/sage_is_ai/
BACKEND_SRC := $$(pwd)/app/backend/:/app/backend/

# (RELEASE_VERSION defined above, near GIT_TAG, so IMAGE_TAG can read it.)

# Architectures to build for
ARCHITECTURES ?= amd64 arm64 # Not used at the moment

# ---------------------------------------------------------------------------
# Security & Dev Tool Paths
# ---------------------------------------------------------------------------
# Auto-detected from PATH. Override via .env or CLI:
#   make scan_sast SEMGREP=/opt/opengrep/bin/opengrep
#
# SEMGREP tries semgrep first, falls back to opengrep (the LGPL community fork).
# Both accept identical CLI flags and rule syntax.
GITLEAKS   ?= $(shell command -v gitleaks 2>/dev/null)
SEMGREP    ?= $(shell command -v semgrep 2>/dev/null || command -v opengrep 2>/dev/null)
BANDIT     ?= $(shell command -v bandit 2>/dev/null)
TRIVY      ?= $(shell command -v trivy 2>/dev/null)
RSVG       ?= $(shell command -v rsvg-convert 2>/dev/null)

# Guard macro: prints a helpful error if a required tool is missing.
# Usage: $(call require_tool,VAR_NAME,tool-name)
define require_tool
	@if [ -z "$($(1))" ]; then \
		echo "Error: $(2) not found in PATH. Run: make install_dev"; \
		exit 1; \
	fi
endef

help:
	@echo "======================================================="
	@echo "  $(IMAGE_NAME) by Startr.Cloud and Startr LLC "
	@echo ""
	@echo 'This is the default make command.'
	@echo "This command lists available make commands."
	@echo ""
	@echo "Usage examples:"
	@echo "  0a) Fresh setup:   make setup        # .env + sibling copies"
	@echo "  0b) .env only:     make setup_env"
	@echo "  1) Build:          make it_build"
	@echo "  2) Run:            make it_run"
	@echo ""
	@echo "  Working on the frontend? Two commands:"
	@echo "    building        make dev      # everything live: Svelte, Python, pages/"
	@echo "    judging it      make review   # the BAKED image, nothing mounted"
	@echo ""
	@echo "    make review LIVE=1     # + pages/ mounted and watched"
	@echo "    make review REBUILD=1  # + it_build first, for Svelte changes"
	@echo ""
	@echo "  A review of your working tree is not a review of the artifact you"
	@echo "  ship, so plain 'make review' is the pass that decides."
	@echo ""
	@echo "  'make dev' seeds admin@example.com / password on its OWN volume"
	@echo "  (sage-ai-dev-data). Use another with: DEV_VOLUME=<name> make dev"
	@echo "  It does NOT graft the example ui-Sprig: one unnamed slot means the"
	@echo "  fragment lands on every page. Working on it? DEV_GRAFT_UI=1 make dev"
	@echo ""
	@echo "Available make commands:"
	@echo ""
	@awk '{ \
		line = line $$0; \
		if (sub(/\\$$/, "", line)) next; \
		if (line ~ /^[a-zA-Z0-9_-]+:.*## /) { \
			split(line, a, /:.*## /); \
			printf "  %-32s %s\n", a[1], a[2]; \
		} \
		line = ""; \
	}' $(firstword $(MAKEFILE_LIST)) | LC_ALL=C sort
	@echo ""
	@echo "  make help_all   every target, including the undocumented ones"
	@echo ""

# It is half of a Poka-Yoke. A target whose name starts with `_` carries no
# `## ` comment, so it cannot appear here — that is how the irreversible release
# steps stay unreachable by accident. Adding a `## ` comment to one would
# advertise a door that is meant to stay shut.

help_all:  ## Every target, including undocumented internals
	@LC_ALL=C $(MAKE) -pRrq -f $(firstword $(MAKEFILE_LIST)) : 2>/dev/null \
		| awk -v RS= -F: '/(^|\n)# Files(\n|$$)/,/(^|\n)# Finished Make data base/ {if ($$1 !~ "^[#.]") {print $$1}}' | sort | grep -E -v -e '^[^[:alnum:]]' -e '^$$@$$'
	@echo ""

# Environment setup helpers
setup_env:  ## Write .env only
	@chmod +x tools/setup_project_env.sh
	@tools/setup_project_env.sh

## setup_siblings — publish distribution.env to the sibling repos.
##
## Verifies that ../homebrew-apps and ../WEB-Sage.Education-docs are checked
## out as siblings. If either is missing, prints the exact `git clone` command
## and exits non-zero (machine stops itself — jidoka). If both are present,
## calls distribution_sync to copy this repo's distribution.env into them.
##
## Run once on a fresh machine. Idempotent — safe to re-run.
setup_siblings:
	@chmod +x tools/setup_siblings.sh
	@tools/setup_siblings.sh

## setup — fresh-machine bootstrap. Runs setup_env + setup_siblings.
setup: setup_env setup_siblings  ## Fresh setup: .env + sibling copies
	@echo ""
	@echo "=== Setup complete ==="
	@echo "    Next: make it_build && make it_run"

NEED_SAGE_RUNTIME = command -v sage-runtime >/dev/null || { echo "Needs sage-runtime: brew tap sage-is/apps && brew tap libkrun/krun && brew trust --tap sage-is/apps libkrun/krun && brew install sage-runtime"; \
	echo "  Until its first release: brew install --HEAD sage-runtime"; exit 1; }

# Docker Desktop to Colima, once per Mac: sage-runtime copies every named
# volume across, then points docker at Colima. Docker Desktop keeps its copy.
migrate_to_colima:  ## Move this Mac from Docker Desktop to Colima (DRY=1 lists, IMAGES=1 brings images)
	@$(NEED_SAGE_RUNTIME)
	sage-runtime migrate $(if $(DRY),--dry-run) $(if $(filter 1,$(IMAGES)),--images)

# A Colima VM made before krunkit was the default is vz. sage-runtime remakes it
# as krunkit on the same disk, with every image and volume.
convert_to_krunkit:  ## Convert this Mac's vz Colima VM to krunkit, data kept (YES=1 converts, else the plan)
	@$(NEED_SAGE_RUNTIME)
	sage-runtime convert $(if $(filter 1,$(YES)),--yes)

# cli/lib/sage-runtime.sh is a copy, so ai-ui needs nothing else installed.
# Edit the tap's lib/sage-runtime.sh, then run this.
runtime_sync:  ## Copy the tap's lib/sage-runtime.sh into cli/lib (edit it in the tap)
	@test -d "$(SIBLING_HOMEBREW)" || { echo "MISSING: $(SIBLING_HOMEBREW)"; echo "  Clone with one of:"; \
		echo "    git clone https://github.com/Sage-is/homebrew-apps.git $(SIBLING_HOMEBREW)"; \
		echo "    git clone git@github.com:Sage-is/homebrew-apps.git $(SIBLING_HOMEBREW)"; exit 1; }
	@test -f "$(SIBLING_HOMEBREW)/lib/sage-runtime.sh" || { \
		echo "MISSING: $(SIBLING_HOMEBREW)/lib/sage-runtime.sh. Update the tap: git -C $(SIBLING_HOMEBREW) pull"; exit 1; }
	@mkdir -p cli/lib
	@if cmp -s "$(SIBLING_HOMEBREW)/lib/sage-runtime.sh" cli/lib/sage-runtime.sh; then echo "  already equal: cli/lib/sage-runtime.sh"; \
	else cp "$(SIBLING_HOMEBREW)/lib/sage-runtime.sh" cli/lib/sage-runtime.sh && echo "  copied:        $(SIBLING_HOMEBREW)/lib/sage-runtime.sh -> cli/lib/sage-runtime.sh"; fi


# A box is a Mac that runs AI-UI (and Trellis) for a team, set up by sage-box
# from the tap, from one file per box in ~/.sage-is/boxes/ that stays out of git.
# BOX has no default: a default would send an update, an apply or a reboot to the
# client's Mac whenever the name was left off. APPLY and REBOOT act on that Mac, so
# only 1 turns them on: APPLY=0 and APPLY=no are the plan.
BOX ?=
box_check:
	@[ -n "$(BOX)" ] || { d="$${SAGE_BOXES_DIR:-$$HOME/.sage-is/boxes}"; names=; for f in "$$d"/*.env; do [ -e "$$f" ] && names="$$names $$(basename "$$f" .env)"; done; \
	echo "Name the box: make $(MAKECMDGOALS) BOX=<name>. Boxes in $$d:$${names:- none}"; exit 1; }
	@command -v sage-box >/dev/null || { echo "sage-box is not installed: brew install sage-is/apps/sage-box"; exit 1; }
box_up: box_check  ## plan a box: BOX=name; APPLY=1 runs the plan, REBOOT=1 restarts it at the end (only 1 counts)
	sage-box $(BOX) $(if $(filter 1,$(APPLY)),--apply) $(if $(filter 1,$(REBOOT)),--reboot)
box_update: box_check  ## brew upgrade, git pull in source mode, trellis-crm update, ai-ui start, verify
	sage-box $(BOX) update
box_status: box_check  ## both apps, the VM, the boot daemon, the newest backup
	sage-box $(BOX) status
# One read verb through the box's read key alone (docs/boxes/access.md in the
# tap). It is the one box target an agent's allow rule names, so it must run
# nothing else. BOX and WHAT are taken unexpanded ($(value), so a $(shell ...)
# typed into them never runs in make), refused with any $ in them, and reach the
# shell as environment variables, never as command text. sage-box refuses any
# verb not on its list.
box_read: export SAGE_BOX_NAME := $(value BOX)
box_read: export SAGE_BOX_WHAT := $(value WHAT)
box_read:  ## one read verb, through the box's read key alone: BOX=name WHAT=probe|backup|power|containers|version
	$(if $(findstring $$,$(value BOX)$(value WHAT)),$(error BOX and WHAT take no $$))
	@command -v sage-box >/dev/null || { echo "sage-box is not installed: brew install sage-is/apps/sage-box"; exit 1; }
	@[ -n "$$SAGE_BOX_NAME" ] && [ -n "$$SAGE_BOX_WHAT" ] || { echo "make box_read BOX=<name> WHAT=probe|backup|power|containers|version"; exit 1; }
	@sage-box "$$SAGE_BOX_NAME" read "$$SAGE_BOX_WHAT"
# Base flags every container run needs. DOCKER_RUN_ARGS and
# TRY_SAGE_DOCKER_RUN_ARGS both extend this — add a flag here and it
# applies to both production and trial runs.
COMMON_RUN_ARGS := --rm -p $(PORT_MAPPING) \
	--add-host=host.docker.internal:host-gateway \
	-v $(ENV_FILE) \
	$(foreach v,$(VAULT_REFS),-e $(v)) \
	$(if $(SPRIG_REGISTRY),-e SPRIG_REGISTRY=$(SPRIG_REGISTRY),) \
	$(if $(SPRIG_REGISTRY_INSECURE),-e SPRIG_REGISTRY_INSECURE=$(SPRIG_REGISTRY_INSECURE),) \
	--name $(CONTAINER_NAME)

# Production run: COMMON + secret-key pass-through + prod volume.
DOCKER_RUN_ARGS := $(COMMON_RUN_ARGS) \
	$(if $(WEBUI_SECRET_KEY),-e WEBUI_SECRET_KEY,) \
	-v $(VOLUME_DATA)

# The dev loop gets its OWN volume, `make dev` seeds an administrator, and a user is only made admin when they are the FIRST to sign up. Every one after this lands on DEFAULT_USER_ROLE, which is `pending`. Sharing sage-ai-data with `it_run` meant the seed silently produced a pending account on any volume that had ever been used, and the ui-Sprig graft was then refused with a permissions error.

# Overridden by DEV_VOLUME, deliberately NOT by VOLUME: that one is set project wide in distribution.env, reusing it here silently points dev back at the shared volume; this variable exists to prevent this.

## To reach a specific one when needed use:  DEV_VOLUME=sage-open-webui make dev
VOLUME_DEV_DATA ?= $(or $(DEV_VOLUME),sage-ai-dev-data):$(or $(DATA_MOUNT),/app/backend/data)

# EXTENDS COMMON_RUN_ARGS, like DOCKER_RUN_ARGS does. It used to restate those
# flags by hand, and it had drifted: SPRIG_REGISTRY was added to COMMON and
# never copied here, so `make dev` reached for ghcr.io and every graft was
# denied. That is the cost of a near-duplicate, and it is why this now extends.
#
# The network and the registry match what e2e and manual-check.sh already do —
# `local-registry` is a container name, so it only resolves on sage-network.
DEV_RUN_ARGS := $(COMMON_RUN_ARGS) \
	--network sage-network \
	-e SPRIG_REGISTRY=$(or $(SPRIG_REGISTRY),local-registry:5000) \
	-p 127.0.0.1:5173:5173 \
	$(if $(WEBUI_SECRET_KEY),-e WEBUI_SECRET_KEY,) \
	-v $(VOLUME_DEV_DATA) \
	-v $(FRONTEND_SRC) \
	-v $(STATIC_SRC) \
	-v $(BACKEND_SRC) \
	-v $$(pwd)/app/svelte.config.js:/app/svelte.config.js \
	-v $$(pwd)/app/vite.config.ts:/app/vite.config.ts \
	-v $$(pwd)/app/tsconfig.json:/app/tsconfig.json \
	-v $$(pwd)/app/postcss.config.js:/app/postcss.config.js \
	-v $$(pwd)/app/tailwind.config.js:/app/tailwind.config.js \
	-v $$(pwd)/app/package.json:/app/package.json \
	-e WATCHFILES_FORCE_POLLING=true \
	-e PAGES_RELOAD_DIRS=/app/backend/sage_is_ai/pages

it_stop:  ## Stop the running container
	$(CONTAINER_RUNTIME) rm -f $(CONTAINER_NAME)

it_clean:
	$(CONTAINER_RUNTIME) system prune -f
	$(CONTAINER_RUNTIME) builder prune --force
	@echo ""

it_gone:
	@echo "Forcefully stopping and removing $(CONTAINER_NAME)..."
	$(CONTAINER_RUNTIME) stop $(CONTAINER_NAME) || true
	$(CONTAINER_RUNTIME) rm -f $(CONTAINER_NAME) || true
	@echo "Container $(CONTAINER_NAME) has been removed"

# Build Docker Image with Branch Name
it_build:  ## Build the Docker image
	$(BUILDX_PREFLIGHT) $(CONTAINER_RUNTIME)
	@echo "Building Docker image with BuildKit enabled..."
	@START=$$(date +%s) && export DOCKER_BUILDKIT=1 && \
	$(CONTAINER_RUNTIME) build --load $(OCI_LABELS) -t $(IMAGE_NAME):$(IMAGE_TAG) \
	            -t $(IMAGE_NAME):latest \
	            -t $(IMAGE_NAME):$(IMAGE_TAG)-$(SAFE_GIT_BRANCH) \
	            -t $(IMAGE_NAME):$(SAFE_GIT_BRANCH) \
	            . && \
	END=$$(date +%s) && \
	printf "⏱  it_build: %dm%02ds\n" $$(( (END-START)/60 )) $$(( (END-START)%60 ))
	@$(NOTIFY_DONE)
	@echo ""

# Build Docker Image without Cache and with Branch Name
it_build_no_cache:  ## Build the image from scratch, no layer cache
	$(BUILDX_PREFLIGHT) $(CONTAINER_RUNTIME)
	@echo "Building Docker image without cache and with BuildKit enabled..."
	@START=$$(date +%s) && export DOCKER_BUILDKIT=1 && \
	$(CONTAINER_RUNTIME) build --no-cache --load $(OCI_LABELS) -t $(IMAGE_NAME):$(IMAGE_TAG) \
	                     -t $(IMAGE_NAME):latest \
	                     -t $(IMAGE_NAME):$(IMAGE_TAG)-$(SAFE_GIT_BRANCH) \
	                     -t $(IMAGE_NAME):$(SAFE_GIT_BRANCH) \
	                     . && \
	END=$$(date +%s) && \
	printf "⏱  it_build_no_cache: %dm%02ds\n" $$(( (END-START)/60 )) $$(( (END-START)%60 ))
	@$(NOTIFY_DONE)
	@echo ""

## dev — the one dev loop. Svelte hot module replacement (HMR) on 5173,
## uvicorn --reload on 8080, pages/ mounted and watched, and an admin seeded,
## so the instance is usable with no follow-up step. Everything is live;
## nothing needs a rebuild or a teardown.
##
## It does NOT graft the example ui-Sprig™: one unnamed slot means the fragment
## lands on every page. Working on it? DEV_GRAFT_UI=1 make dev
dev: sprig_registry  ## Everything live: Svelte HMR, Python reload, pages/
	$(VAULT) $(CONTAINER_RUNTIME) run $(DEV_RUN_ARGS) $(IMAGE_NAME):$(IMAGE_TAG) bash -c "/app/backend/restore_backup_start.sh dev"

dev_run: dev

## dev_bg — the same dev container, detached, so Sibling repos' demo target
## (Trellis: `make demo_up`) can bring it up without holding a terminal.
## Everything else is `dev`: same mounts, same volume, same seeded admin.
## The container is named after the git remote (sage-is-ai-ui here, another on
## a fork); the last line prints it. `make it_stop` stops it.
dev_bg: sprig_registry  ## dev, detached
	@$(CONTAINER_RUNTIME) rm -f $(CONTAINER_NAME) >/dev/null 2>&1 || true
	$(VAULT) $(CONTAINER_RUNTIME) run -d $(DEV_RUN_ARGS) $(IMAGE_NAME):$(IMAGE_TAG) bash -c "/app/backend/restore_backup_start.sh dev" >/dev/null
	@for i in $$(seq 1 60); do curl -fsS http://localhost:$(LOCAL_PORT)/health >/dev/null 2>&1 && break; sleep 2; done
	@echo "ai-ui dev (detached) -> http://localhost:$(LOCAL_PORT)/  (container $(CONTAINER_NAME))"

# Run targets
it_run:  ## Run the built image
	$(VAULT) $(CONTAINER_RUNTIME) run $(DOCKER_RUN_ARGS) $(IMAGE_NAME):$(IMAGE_TAG)

it_run_ghcr:
	$(VAULT) $(CONTAINER_RUNTIME) run $(DOCKER_RUN_ARGS) $(GHCR_IMAGE_NAME):$(IMAGE_TAG)

# Combined build and run
it_build_n_run: it_build
	@make it_run


# Build and run with a throwaway volume (fresh-install test)
# Cleans up the test volume on exit so it's ready for the next run.
it_build_n_test_fresh: it_build
	@echo "Running with fresh test volume (sage-test-data)..."
	-$(CONTAINER_RUNTIME) run --rm -p $(PORT_MAPPING) -v sage-test-data:/app/backend/data $(IMAGE_NAME):latest
	-$(CONTAINER_RUNTIME) volume rm sage-test-data 2>/dev/null || true
	@echo "Test volume cleaned up."

# ---------------------------------------------------------------------------
# DB Upgrade Smoke Test
# ---------------------------------------------------------------------------
# Verifies that migrations (Peewee + Alembic) apply cleanly against a prior-
# version database snapshot.  Archives live in tools/db_snapshots/ (gitignored,
# synced via SyncThing / Backblaze B2).
#
# Usage:
#   make it_build            # build current image first
#   make test_db_upgrade     # run migration against archived DB
#
# The test copies the snapshot to a temp directory so the original is never
# mutated, boots the app inside Docker, and exits after migrations complete.
DB_SNAPSHOT_DIR := tools/db_snapshots
DB_SNAPSHOT ?=
DB_TEST_CONTAINER := sage-db-upgrade-test

test_db_upgrade:
	@if [ ! -d "$(DB_SNAPSHOT_DIR)" ] || [ -z "$$(ls $(DB_SNAPSHOT_DIR)/*.sqlite 2>/dev/null)" ]; then \
		echo "Error: No .sqlite files found in $(DB_SNAPSHOT_DIR)/"; \
		echo "Place a DB snapshot (e.g. webui.1.1.1.db.sqlite) there first."; \
		echo "See $(DB_SNAPSHOT_DIR)/README.md for details."; \
		exit 1; \
	fi
	@echo "=== DB Upgrade Smoke Test ==="
	@# Copy snapshot to temp dir so container writes don't mutate the original
	@TMPDIR=$$(mktemp -d "$(AI_UI_TMP)/db-test.XXXXXX") && \
	SNAPSHOT=$$([ -n "$(DB_SNAPSHOT)" ] && echo "$(DB_SNAPSHOT_DIR)/$(DB_SNAPSHOT)" || ls -1 $(DB_SNAPSHOT_DIR)/*.sqlite | head -1) && \
	cp "$$SNAPSHOT" "$$TMPDIR/webui.db" && \
	echo "Source: $$SNAPSHOT ($$(du -h "$$SNAPSHOT" | cut -f1))" && \
	echo "Testing migrations against $(IMAGE_NAME):$(IMAGE_TAG)..." && \
	$(CONTAINER_RUNTIME) run --rm \
		-v "$$TMPDIR:/app/backend/data" \
		-v $(ENV_FILE) \
		--add-host=host.docker.internal:host-gateway \
		--name $(DB_TEST_CONTAINER) \
		$(IMAGE_NAME):$(IMAGE_TAG) \
		bash -c '. /app/.env 2>/dev/null; [ -z "$$WEBUI_SECRET_KEY" ] && export WEBUI_SECRET_KEY=db-upgrade-test; cd /app/backend && timeout 60 python -c "from sage_is_ai.config import run_migrations; print(\"Migrations OK\")"' \
	&& echo "DB upgrade test PASSED ✓" \
	|| { echo "DB upgrade test FAILED ✗"; rm -rf "$$TMPDIR"; exit 1; }; \
	rm -rf "$$TMPDIR"

# wizard_smoke — drive the AI Engine setup wizard end-to-end via API.
#
# Boots a clean container off $(IMAGE_NAME):$(IMAGE_TAG), signs up the
# canonical test user (test@example.com / zaq12wsx — convention; never use
# in production), triggers the wizard, polls until the embedding model is
# ready, and exercises the file-upload → add-to-knowledge-base path that
# returns 400 when ml_packages is broken. Exits non-zero on any failure.
#
# Use this BEFORE pushing :latest to GHCR. The structural alternative
# (build-time stage that catches conflicts before tagging) lands once we
# prove this loop is stable.
wizard_smoke: sprig_registry  ## Install-wizard smoke, grafting from the local registry
	@scripts/wizard-smoke.sh $(IMAGE_NAME):$(IMAGE_TAG)

# ml_lock — regenerate app/backend/requirements-ml.lock, the closure the AI
# Engine wizard installs when no Sprig serves the model. It runs the image's
# own uv (the Dockerfile pins it), so the lock resolves for the Linux the wizard
# runs on, and starts from the current lock, so only UPGRADE="pkg ..." moves.
# --emit-index-url writes the index lines into the lock: the wizard's
# `uv pip install -r` then takes torch from the CPU index the compile used.
# A Mac-compiled lock without them pulled 19 unpinned CUDA packages (2026-11-03).
# wizard_smoke_ml_lock — the wizard smoke on the legacy path, with this tree's
# lock mounted over the image's: paraphrase-MiniLM-L3-v2 has no cultivar, so the
# wizard installs the lock and embeds in-process. Run it after `ml_lock`.
wizard_smoke_ml_lock: sprig_registry  ## Install-wizard smoke on the in-process ML path, with this tree's lock
	@INSTALL_TIMEOUT_SEC=$${INSTALL_TIMEOUT_SEC:-1500} \
	 WIZARD_SMOKE_DOCKER_ARGS="-e RAG_EMBEDDING_MODEL=sentence-transformers/paraphrase-MiniLM-L3-v2 -v $(CURDIR)/app/backend/requirements-ml.lock:/app/backend/requirements-ml.lock:ro" \
	 scripts/wizard-smoke.sh $(IMAGE_NAME):$(IMAGE_TAG)

ml_lock:  ## Regenerate the ML lock in the image; UPGRADE="pkg ..." moves those packages
	@$(CONTAINER_RUNTIME) run --rm --entrypoint uv -v "$(CURDIR)/app/backend:/w" -w /w $(IMAGE_NAME):$(IMAGE_TAG) \
		pip compile requirements-ml.in -o requirements-ml.lock --generate-hashes --quiet \
		--python-version 3.11 --index-strategy first-index --emit-index-url \
		$(foreach p,$(UPGRADE),--upgrade-package $(p))

# sprig_registry — idempotent: ensures the local OCI registry (dev-machine
# artifact store for `oras`-delivered Sprigs™) is up on sage-network. Does
# NOT seed it — a fresh registry is empty; see TODO.md for the packaging-
# script gap (only sprig-embedding-minilm-onnx has a build script in git;
# the other 11 catalog artifacts on this machine have no in-repo recipe).
sprig_registry:
	@scripts/gates/docker-preflight.sh registry $(CONTAINER_RUNTIME)
	@$(CONTAINER_RUNTIME) network inspect sage-network >/dev/null 2>&1 || $(CONTAINER_RUNTIME) network create sage-network >/dev/null
	@$(CONTAINER_RUNTIME) ps --format '{{.Names}}' | grep -qx local-registry || { \
		echo "== starting local-registry (sage-network, data in $(SPRIG_REGISTRY_DATA)) =="; \
		$(CONTAINER_RUNTIME) rm -f local-registry >/dev/null 2>&1 || true; \
		$(CONTAINER_RUNTIME) run -d --name local-registry --network sage-network -p 5000:5000 \
			-v "$(SPRIG_REGISTRY_DATA):/var/lib/registry" registry:2 >/dev/null; \
		for i in $$(seq 1 30); do curl -fsS http://localhost:5000/v2/ >/dev/null 2>&1 && break; sleep 0.5; done; \
	}
	@echo "local-registry: up ($$(curl -fsS http://localhost:5000/v2/_catalog 2>/dev/null || echo 'unreachable'))"

# sprig_smoke — the Sprig™ lifecycle gate: bare boot, clean 503s with graft
# pointers, every capability grafts back (fresh container each run).
sprig_smoke: it_build sprig_registry  # Sprig lifecycle: graft, restart, refuse, graft back
	@scripts/smoke/sprig-lifecycle.sh $(IMAGE_NAME):$(IMAGE_TAG)

# e2e_both — run the suite against BOTH implementations of every migrated
# surface: once with SURFACE_TARGET=legacy (the SvelteKit routes users reach
# today) and once with =nobuild (the server-rendered replacements). The
# migration's core rule is that a spec is green against both; running it twice
# by hand is how that rule quietly becomes "green against whichever one was
# checked last". Surfaces are registered in app/cypress/support/surfaces.ts.
e2e_both: it_build sprig_registry  # Cypress against BOTH surfaces: legacy and nobuild
	@echo "===== SURFACE_TARGET=legacy ====="
	@CYPRESS_SURFACE_TARGET=legacy scripts/e2e/run-cypress.sh $(IMAGE_NAME):$(IMAGE_TAG)
	@echo ""
	@echo "===== SURFACE_TARGET=nobuild ====="
	@CYPRESS_SURFACE_TARGET=nobuild scripts/e2e/run-cypress.sh $(IMAGE_NAME):$(IMAGE_TAG)

# pipefail_lint — refuse `docker logs|curl | grep -q` in scripts/. Under
# `set -o pipefail` a MATCH returns 141 (grep exits, writer takes SIGPIPE), so
# the assertion inverts. Cost two gates before it was chased; the mechanism is
# proved both ways by scripts/smoke/pipefail-grep-fixture.sh.
pipefail_lint:  # Gate: no unbounded-writer `| grep -q` in scripts/
	@scripts/lint-pipefail-grep.sh

# pipefail_fixture — proves BOTH that the trap is real and that gate.sh's
# helpers fix it. A device that fixes nothing looks identical to one that works
# unless the broken shape is asserted too.
pipefail_fixture:  # Fixture: prove the pipefail trap is real
	@scripts/smoke/pipefail-grep-fixture.sh

# in_container_tools — nothing calls curl, jq, pip or oras INSIDE the rootstock.
# The image ships none of them since 3.2.1, and the Dockerfile's cuts-stay-cut
# check fails a build that brings one back. A script that still expects one
# would fail only when it ran, often minutes into a gate; this finds it at lint
# time and names the replacement. The self-test proves the detector bites.
in_container_tools:  # Gate: no in-container curl/jq/pip/oras (scripts, runtime, Dockerfile)
	@python3 scripts/gates/in_container_tools.py --self-test
	@python3 scripts/gates/in_container_tools.py

# ui_sprig_gate — what the ui-Sprig™ contract REFUSES: off-origin references,
# framing, interpreted script attributes, script without an admin's per-Sprig
# grant, and anything framework-sized. The Cypress spec walks the happy path;
# this walks the side that matters for a marketplace.
ui_sprig_gate: it_build  # Gate: ui-Sprig refusals (off-origin, framing, script)
	@scripts/smoke/ui-sprig-validator.sh $(IMAGE_NAME):$(IMAGE_TAG)

# sprig_durability — grafts survive a FULL container recreation, restored
# offline from the data volume (state.json + boot reconcile + cached tar).
# Stops local-registry mid-test to prove no-network restore; restarts it after.
sprig_durability: it_build sprig_registry  # Gate: grafts survive a full container recreation, offline
	@scripts/smoke/sprig-durability.sh $(IMAGE_NAME):$(IMAGE_TAG)

# sprig_publish — push every local sprig tag to ghcr.io/sage-is and GATE on
# public visibility (fails with fix URLs for any non-public package; GitHub
# has no API for the flip). Idempotent — run after any build-sprig-*.sh.
# After signing (sprig_sign), run with FORCE=1: manifests changed digest.
sprig_publish: sprig_registry  # Push every local Sprig tag to the registry, gate on public pull
	@DEST=$(REGISTRY) ORG=$(notdir $(REGISTRY)) scripts/publish-sprigs.sh

# sprig_sign — minisign-sign every artifact tag in the local registry, in
# place (SIGN_KEY=<secret key> required; tar bytes unchanged so sha256 pins
# hold). Then: FORCE=1 make sprig_publish. Third parties verify: minisign -Vm.
sprig_sign: sprig_registry
	@scripts/sign-sprigs.sh

# ---------------------------------------------------------------------------
# Catalog orchestration — build + sign + publish the WHOLE Sprig™ catalog in
# one command, multi-arch, to $(REGISTRY). The connective tissue over the
# per-artifact build-sprig-*.sh recipes and the sprig_sign/sprig_publish gates.
# ---------------------------------------------------------------------------

# catalog_prep — one-time-ish prerequisites for catalog_build: the shared
# Docker network + local registry (via sprig_registry). Cheap + idempotent.
# The GGUF/whisper recipes also need their static server binaries staged first
# — see each scripts/build-sprig-*.sh header (LLAMA_BIN, etc.).
catalog_prep: sprig_registry
	@echo "== catalog_prep: sage-network + local-registry:5000 up =="

# Neutral artifacts build ONCE (arch-independent bytes); arch-bound artifacts
# build per entry in $(ARCHES). As the recipe-less artifacts get their
# build-sprig-*.sh (roadmap 8.J), add them to the matching list.
CATALOG_NEUTRAL_RECIPES := build-sprig-minilm.sh
CATALOG_ARCH_RECIPES    := build-sprig-vector-chroma.sh build-sprig-rag-loaders.sh \
	build-sprig-export-document.sh build-sprig-reranker.sh build-sprig-whisper.sh

# catalog_build — build EVERY Sprig™ artifact into the local registry
# (localhost:5000), the staging area sign+publish read from. Idempotent — re-run
# after editing a recipe. Heavy: pulls models + runs buildx per arch. ARCHES
# selects host arches (default: arm64 amd64). Each recipe prints the tar.zst
# sha256 to pin in the supervisor CATALOG (per-arch entries -> arches overrides).
# The amd64 check comes before catalog_prep: a registry it started in a krunkit
# VM would hold port 5000 against the build VM's.
catalog_build: _catalog_amd64_preflight catalog_prep
	@echo "== catalog_build -> local-registry:5000 (arches: $(ARCHES)) =="
	@env REGISTRY=localhost:5000 INSECURE=1 NETWORK=sage-network THEME=workshop-bio  scripts/build-sprig-theme.sh
	@env REGISTRY=localhost:5000 INSECURE=1 NETWORK=sage-network THEME=workshop-math scripts/build-sprig-theme.sh
	@for r in $(CATALOG_NEUTRAL_RECIPES); do \
	  echo "-- neutral: $$r --"; \
	  env REGISTRY=localhost:5000 INSECURE=1 NETWORK=sage-network scripts/$$r || exit 1; \
	done
	@for a in $(ARCHES); do for r in $(CATALOG_ARCH_RECIPES); do \
	  echo "-- $$a: $$r --"; \
	  env REGISTRY=localhost:5000 INSECURE=1 NETWORK=sage-network ARCH=$$a PLATFORM=linux/$$a scripts/$$r || exit 1; \
	done; done
	@echo "== catalog_build complete; pins printed above -> app/backend/sage_is_ai/sprigs/supervisor.py CATALOG =="

_catalog_amd64_preflight:
	$(if $(filter amd64,$(ARCHES)),$(AMD64_PREFLIGHT))

# catalog_release — build -> sign -> publish the whole Sprig™ catalog to
# $(REGISTRY). This is the SPRIGS-CHANGED path (new sprig, tag bump, new
# arch) — NOT part of a platform release: artifacts are immutable per tag and
# the image ships sha256 pins, so redistributing the platform never rebuilds
# sprigs (see `ship`). SIGN_KEY=<secret key> signs every artifact (else
# publishes UNSIGNED). Reuses the sprig_sign + sprig_publish gates.
catalog_release: catalog_build
	@if [ -n "$(SIGN_KEY)" ]; then \
	  $(MAKE) sprig_sign && FORCE=1 $(MAKE) sprig_publish; \
	else \
	  echo "NOTE: SIGN_KEY unset -> publishing UNSIGNED artifacts to $(REGISTRY)"; \
	  $(MAKE) sprig_publish; \
	fi
	@echo "== catalog_release complete -> $(REGISTRY) =="

# ship — the ONE button for a PLATFORM release: publish the app VERSION
# (multi-arch image + gitflow finish) to $(REGISTRY), then VERIFY the Sprig™
# catalog the image pins is published there (sprig_publish is idempotent —
# copies only missing tags, gates anonymous pullability; already-published
# artifacts are untouched, nothing is rebuilt). Cleanly modular: the image
# and the catalog version independently — upgrading the deployment is `ship`;
# changing a sprig is `catalog_release`. Run from a release/hotfix branch —
# _release_and_push_GHCR gates on release_smoke, which accepts both shapes.
#
# THIS IS THE ONLY PUBLIC WAY TO PUBLISH, and that is the point. The steps below
# it are private (leading underscore, absent from `make help`) because three
# doors existed here and the documented one skipped sprig_publish, which shipped
# a Sprig that nobody outside could pull. Hotfixes come through here too.
ship: _release_and_push_GHCR sprig_publish  # Publish a release or hotfix: image to GHCR + Sprig catalog + brew formula
	@echo ""
	@echo "=== image published + catalog verified at $(REGISTRY) ==="
	@# Last, so a brew hiccup can never hold back the image or the catalog.
	@echo ""
	@echo "=== Pointing brew's ai-ui formula at $(IMAGE_TAG) in $(SIBLING_HOMEBREW) ==="
	@$(MAKE) -C $(SIBLING_HOMEBREW) ai_ui_formula
	@echo "=== ship complete. Then: commit and push $(SIBLING_HOMEBREW); brew users get $(IMAGE_TAG) from its develop ==="

# upgrade_gate — boot THIS image on a COPY of a production data snapshot
# (default: newest tools/db_snapshots/*) and prove the upgrade path: DB
# migrations, user/chat survival, legacy RAG config degrading cleanly,
# chromadb opening the production vector store post-graft, themes, and the
# amd64 arch-guard rehearsal. SNAPSHOT=path overrides; KEEP=1 leaves it up
# for the Cypress half (cypress/e2e/upgrade/). Snapshots are read-only.
#
# IMAGE_TAG is optional: on a release/hotfix branch it is inferred from the
# branch name (release/3.0.0 -> 3.0.0), else the latest git tag, else latest.
# Override with IMAGE_TAG=X.Y.Z to gate an arbitrary tag.
upgrade_gate: sprig_registry  # Boot this image on a copy of a production snapshot
	@echo "[upgrade_gate] gating $(IMAGE_NAME):$(IMAGE_TAG)  (IMAGE_TAG inferred from branch; override with IMAGE_TAG=X.Y.Z)"
	@scripts/smoke/upgrade-gate.sh $(IMAGE_NAME):$(IMAGE_TAG) $(SNAPSHOT)

# sprig_signing — the artifact-signing gate: signs two small artifacts with
# the committed DEV fixture key, boots with SPRIG_REQUIRE_SIGNED=1, and
# proves all four paths — verified graft, unsigned refused, tampered-sig
# refused, and restart re-verifying the cached signature offline.
sprig_signing: it_build sprig_registry  # Gate: the four Sprig signing paths
	@scripts/smoke/sprig-signing.sh $(IMAGE_NAME):$(IMAGE_TAG)

# parity_gate — GGUF embedding cultivars vs sentence-transformers reference
# (Poka-Yoke: the Korean-probe canary; rerun on every llama.cpp tag bump).
parity_gate:  # Gate: GGUF embedding parity (needs 8.I.3 artifacts; llama.cpp bumps)
	@scripts/gates/embedding-parity/run-gate.sh

# reload_gate — proves the development reloader's ON state.
# `pages-dev-reload.cy.ts` covers the OFF state in the normal suite; the ON
# state needs a container booted with PAGES_RELOAD_DIRS and a tree mounted over
# the image, which no browser driver can arrange. Boots its own throwaway
# container and edits a COPY of pages/, never the working tree.
reload_gate:  # Prove the development reloader's ON state
	@scripts/gates/dev-reload/run-gate.sh

# surface_budget — a migrated surface must weigh LESS than the one it replaces,
# and the app-wide floor must not grow. Boots this image on a COPY of a
# production snapshot (~3 min), measures every route three times via
# cypress/e2e/upgrade/route-payload.cy.ts, then judges the medians.
#
# BYTES ONLY, on purpose: decoded bytes repeat to within 0.1 kB, while times
# swing 2x on the same route. Gating a noisy quantity produces a flaky gate, and
# a flaky gate gets disabled — taking the real check with it.
#
# Registering a surface in cypress/support/surfaces.ts is what enrols it here.
# There is no second list to keep in step.
surface_budget: it_build  # Gate: a migrated surface weighs less than the one it replaces
	@scripts/gates/surface-budget/run-gate.sh $(IMAGE_NAME):$(IMAGE_TAG)

# review / review_live / review_rebuild — bring up a Rootstock™ for a HUMAN.
#
# Phase S made the human pass a standing condition: a green suite is the
# weakest evidence on an interactive surface. These three are the same script
# in three modes, and which one you want depends on what you are doing:
#
#   review          the BAKED image, nothing mounted. This is the pass that
#                   decides whether something ships, because a review of your
#                   working tree is not a review of the artifact.
#   review_live     pages/ mounted AND watched. Save a .css and the stylesheet
#                   swaps in place; save a .py and the app restarts itself and
#                   the tab reloads. No rebuild, no manual restart.
#   review_rebuild  it_build first — the escape hatch for the one thing a mount
#                   cannot cover, which is the SPA bundle.
#
# Both non-rebuild targets keep the data volume (REUSE_DATA=1), so flipping
# between them costs a boot rather than a boot plus re-seeding an admin and
# re-grafting the ui-Sprig.
#
# THE GATES DELIBERATELY HAVE NO SUCH SWITCH. `e2e`, `e2e_both` and
# `wizard_smoke` always boot the baked image with nothing mounted, because a
# guard-rail that ran against a working tree would be testing something we do
# not ship. Do not add a live mode to them.
review:  # Review the BAKED image, nothing mounted
	@if [ "$(REBUILD)" = "1" ]; then $(MAKE) it_build; fi
	@KEEP=1 REUSE_DATA=1 $(if $(LIVE),LIVE=1,) scripts/manual-check.sh --graft-ui

# Aliases. The three targets above were three preset calls to one script that
# already reads LIVE/KEEP/REUSE_DATA from the environment, so they collapsed
# into `review` plus two flags. These stay because six docs and a month of
# muscle memory point at them, and an alias costs one line.
review_live:
	@$(MAKE) review LIVE=1

review_rebuild:
	@$(MAKE) review REBUILD=1

# e2e — headless Cypress from a pinned sibling container (no npm on host);
# videos land in app/cypress/videos. e2e_watch — same, but interactive GUI
# served at http://localhost:6080/vnc.html (noVNC; a WebRTC alternative is
# backlogged).
# Depends on sprig_registry for the same reason e2e_heavy does: run-cypress.sh
# points the app at SPRIG_REGISTRY=local-registry:5000, so with that container
# stopped the vector-chroma deliver test waits 180s and then reports
# "expected 'sprouted' to equal 'delivered'" — a message that names everything
# except the reason. The target is idempotent, so this costs a `docker ps`.
# Poka-yoke: the image must be built from HEAD. On 2026-09-24 this target ran
# the 3.2.0 specs against a five-week-old 3.1.0 image and reported 47 of 48
# green: the suite tested nothing that was about to ship.
e2e: sprig_registry  # Cypress against the built image
	@rev=$$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' $(IMAGE_NAME):$(IMAGE_TAG) 2>/dev/null); \
	head=$$(git rev-parse HEAD); \
	if [ "$$rev" != "$$head" ] && [ -z "$(E2E_ALLOW_STALE)" ]; then \
		echo "e2e: $(IMAGE_NAME):$(IMAGE_TAG) was built from $${rev:-an unknown commit}; HEAD is $$head."; \
		echo "     Run 'make it_build' first, or E2E_ALLOW_STALE=1 to test that image anyway."; exit 1; \
	fi
	@scripts/e2e/run-cypress.sh $(IMAGE_NAME):$(IMAGE_TAG)

# e2e_heavy — opt-in heavy cultivar grafts through the real admin UI:
# bge-large-en-v1.5 (~600MB+ OCI artifact) top-grafted by minilm-onnx-inhoused
# with the 1024→384 width warning asserted. Zero egress (registry-only) since
# the all-MiniLM-onnx live-pull entry was retired 2026-07-05.
# Deliberately in NO gauntlet — run it when you want the big ones proven.
e2e_heavy: sprig_registry
	@SPEC='cypress/e2e/heavy/*.cy.ts' scripts/e2e/run-cypress.sh $(IMAGE_NAME):$(IMAGE_TAG)

e2e_watch:
	@scripts/e2e/run-cypress-watch.sh $(IMAGE_NAME):$(IMAGE_TAG)

# gauntlet — build the image and walk the Sprig™ lifecycle against it.
gauntlet: it_build sprig_smoke  # Build + Sprig lifecycle smoke

# gauntlet_fast — every gate that runs on a bare checkout with nothing but this
# host. No image, no container, no recorded state. Seconds, not minutes.
#
# This is the pre-push hook (.pre-commit-config.yaml, pre-push stage). Speed is
# the whole design: the full gauntlet was wired to a pre-push hook once and
# never switched on, because a hook costing minutes is a hook people bypass,
# and a bypassed hook protects nothing. Everything heavier runs in gauntlet_full
# and on the CI runner.
#
# The *_teeth members are the point. They prove their gate can still fail. Until
# now not one of them was wired into anything, which left this repo full of
# gates nobody had watched fail.
#
# THE TWO RATCHETS ARE DELIBERATELY ABSENT. `cognitive_complexity` and
# `chat_path_structure` both need a baseline.json that .gitignore excludes and
# that has never been committed, so both hard-fail on any checkout that has not
# recorded one locally — every fresh clone, and every CI runner. They stay
# hand-run tools; run them yourself after `--tighten` records a baseline.
# `chat_path_structure_teeth` DOES belong here: it builds its own sample and
# proves the structural detectors still fire without needing a baseline at all.
gauntlet_fast: privacy_tests cut_tests_host cli_tests runtime_tests deploy_tests pipefail_lint pipefail_fixture \
               in_container_tools ruff_gate docs_gate board_cites startr_props_check tracked_size \
               sprig_capabilities_check startr_swap_check \
               distribution_verify tags_annotated \
               chat_path_structure_teeth sprig_capabilities_teeth \
               startr_swap_teeth tags_annotated_teeth docs_gate_teeth board_cites_teeth startr_props_teeth tracked_size_teeth  # Gate: host-only gates, seconds (pre-push hook)

# cli_tests — the brew CLI in cli/: runtime choice, nuke, the credential repair.
# Stand-in docker, colima and open commands; macOS only, seconds.
cli_tests:  ## Gate: the ai-ui CLI's unit tests (host, seconds)
	@cd cli && python3 -B -m unittest discover -s tests -q

# runtime_tests — the docker preflights, the disk gate and the runtime targets
# above, with stand-in docker, podman, gh and sage-runtime; seconds.
runtime_tests:  ## Gate: docker preflights, disk gate and runtime targets (host, seconds)
	@cd scripts/gates && python3 -B -m unittest -q test_runtime

# privacy_tests — the privacy engine and the admin's off-switches, on the host,
# no database, well under a second. Privacy is ON by default for external
# connections from 3.2.0, so a regression here is a default-on defect.
privacy_tests:  ## Gate: privacy engine + off-switch unit tests (host, <1s)
	@cd app/backend && python3 -m unittest -q sage_is_ai.privacy.test_engine sage_is_ai.privacy.test_hooks

# rootstock_test — the Rootstock's own gates. The budget and the ratchet count
# this checkout. The security tests drive a running box: RS_BASE_URL, by default
# the throwaway box scripts/rootstock/dev-box.sh starts on :8181, with the mock
# provider (rootstock/tests/security/_mock_provider.py) running on sage-network
# as rs-mock (`dev-box.sh mock` starts it): 8098 inside the network, :8182 on the
# host, because :8098 on the host belongs to the sprig_signing and surface_budget
# gates. Two modules skip on a box without document
# reading; run those against a box with vector-chroma, rag-loaders and an
# embedding Sprig grafted. The modules that need the box's secret for a forged
# token read RS_SECRET_KEY_FILE and skip without it.
rootstock_test:  ## Gate: Rootstock budget, legacy ratchet, and the security tests against a box (RS_BASE_URL)
	@cd app/backend && python3 sage_is_ai/rootstock/tests/test_budget.py && python3 sage_is_ai/rootstock/tests/test_legacy_ratchet.py
	@cd app/backend && RS_BASE_URL=$(or $(RS_BASE_URL),http://localhost:8181) python3 -m unittest discover -s sage_is_ai/rootstock/tests/security -t . -p 'test_*.py'

# cut_tests — unit tests for what replaced the 3.2.1 cuts. The host half needs
# only the standard library. image_unit_tests runs all of them where bcrypt,
# SQLAlchemy and httpx exist: inside the built image, against its own code.
#   test_passwords   passlib-made hashes still verify (bcrypt called directly)
#   test_legacy_db   fresh / pre-March / pre-alembic databases (peewee's job)
#   test_oci         the Sprig pull's refusals (ORAS's job)
#   test_runtime_install, test_localhttp   uv commands, the curl replacement
cut_tests_host:  # Gate: uv command + localhttp unit tests (host, seconds)
	@cd app/backend && python3 -B -m unittest -q sage_is_ai.utils.test_runtime_install sage_is_ai.utils.test_localhttp sage_is_ai.utils.test_embed

image_unit_tests: it_build  ## Gate: the 3.2.1 cuts' unit tests, inside the built image
	@$(CONTAINER_RUNTIME) run --rm --entrypoint python3 $(IMAGE_NAME):$(IMAGE_TAG) -B -m unittest -q \
		sage_is_ai.utils.test_passwords sage_is_ai.internal.test_legacy_db sage_is_ai.sprigs.test_oci \
		sage_is_ai.utils.test_runtime_install sage_is_ai.utils.test_localhttp sage_is_ai.utils.test_chat_path_guards
	@# The routers read env.py on import: a throwaway key and database, never the app's.
	@$(CONTAINER_RUNTIME) run --rm --entrypoint python3 -e WEBUI_SECRET_KEY=unit-test-only \
		-e DATA_DIR=/tmp -e DATABASE_URL=sqlite:////tmp/unit.db $(IMAGE_NAME):$(IMAGE_TAG) -B -m unittest -q \
		sage_is_ai.routers.test_spaces_agent_model sage_is_ai.routers.test_spaces_agent_access \
		sage_is_ai.routers.test_models_reindex sage_is_ai.routers.test_openai_model_list sage_is_ai.pages.test_agents_page sage_is_ai.pages.test_changelog_links sage_is_ai.utils.test_gone_models \
		sage_is_ai.sprigs.test_vector_reactivate sage_is_ai.utils.test_session_user \
		sage_is_ai.utils.test_hidden_connections sage_is_ai.sprigs.test_prune_and_evict \
		sage_is_ai.routers.test_vector_db_status sage_is_ai.routers.test_tinker_node \
		sage_is_ai.utils.test_chat_guards sage_is_ai.utils.test_cors sage_is_ai.utils.test_security_headers \
		sage_is_ai.utils.test_embed sage_is_ai.routers.test_embed sage_is_ai.routers.test_embed_forms sage_is_ai.routers.test_embed_transcripts sage_is_ai.routers.test_embed_self sage_is_ai.routers.test_embed_guards sage_is_ai.routers.test_embed_sites \
		sage_is_ai.routers.test_indexing sage_is_ai.routers.test_whats_new sage_is_ai.routers.test_batch_ownership sage_is_ai.routers.test_steady_loop sage_is_ai.routers.test_connection_headers sage_is_ai.routers.test_chat_timeline sage_is_ai.routers.test_folder_deletion \
		sage_is_ai.privacy.test_insist

# tags_annotated — refuse to publish a lightweight v* tag.
#
# finish_flow cuts tags with `git tag -a`. A human typing `git tag -f` does not,
# which is how v3.1.0 became the only lightweight tag in this repo's history.
# Scoped to tags NOT yet on origin, so an already-published one does not block
# every push. See the script header for why this is not a reference-transaction
# hook: that one fires on fetch and would break `git fetch` here.
tags_annotated:  # Gate: no lightweight v* tag may be published
	@scripts/hooks/no-lightweight-tags.sh

tags_annotated_teeth:  # Prove the lightweight-tag gate can fail
	@scripts/hooks/no-lightweight-tags.sh --self-test

# gauntlet_full = gauntlet_fast + everything that needs a built image or the
# network. The host-only list is named ONCE, above, so the two cannot drift.
#
# Order no longer carries meaning for correctness: every member below declares
# `it_build` itself, so a clean machine builds once and runs the lot. It used to
# matter and it used to be wrong — the image fixtures sat 8th-12th while the only
# thing that built an image sat 13th.
#
# surface_budget stays last. It costs ~3 minutes for its snapshot boot and it is
# the only member that judges what the migration CLAIMS — that a server-rendered
# surface is lighter than the SvelteKit one it replaces — rather than whether the
# code runs.
#
# parity_gate is NOT a member, deliberately. It exits 0 when its multi-gigabyte
# GGUF artifacts are absent, which is right on a laptop and fatal in a rollup: on
# any machine that has never built them it reports success forever and the
# Korean-probe canary watches nothing. A permanently-skipping member is worse
# than no member, because it turns an absence into a green tick. Run it where its
# own header says it belongs — on a llama.cpp tag bump — with `make parity_gate`.
gauntlet_full: gauntlet_fast manifest_verify_fixture \
               reasoning_tag_fixture reasoning_finalizer_fixture \
               tool_call_accumulator_fixture \
               serialize_blocks_fixture serialize_blocks_fixture_teeth \
               chat_response_oracle chat_response_oracle_teeth \
               gauntlet sprig_durability sprig_signing ui_sprig_gate \
               e2e_both scan_container surface_budget image_unit_tests  # Gate: the full local suite (builds an image)

# it_build_amd64 — build an amd64 image via buildx + --load.
#
# Useful on Apple Silicon to validate the same image teammates will run
# on x86_64 Linux hosts (CapRover, GHCR consumers, etc). Slower than the
# native build because layers are emulated. Tag is suffixed `-amd64` so
# it sits beside the host-arch image without overwriting it.
it_build_amd64:  # Build an amd64 image via buildx (validates x86_64 hosts)
	$(AMD64_PREFLIGHT)
	$(BUILDX_PREFLIGHT)
	@echo "Building Docker image for linux/amd64 via buildx..."
	@docker buildx build --platform linux/amd64 --load $(OCI_LABELS) \
	    -t $(IMAGE_NAME):$(IMAGE_TAG)-amd64 \
	    .
	@$(NOTIFY_DONE)
	@echo ""

# cross_smoke — build the amd64 image then smoke it via QEMU.
#
# End-to-end cross-arch verification on a single host. Same flow as
# `wizard_smoke` but with PLATFORM=linux/amd64 and a longer timeout
# because QEMU emulation is 3-5x slower than native. Use this in place
# of "ask a teammate to run smoke on amd64."
cross_smoke: it_build_amd64
	@INSTALL_TIMEOUT_SEC=2700 PLATFORM=linux/amd64 \
	  scripts/wizard-smoke.sh $(IMAGE_NAME):$(IMAGE_TAG)-amd64

# release_smoke — one-button pre-flight for the current release branch.
#
# Refuses to run unless on `release/X.Y.Z`. Derives the version from the
# branch name (no IMAGE_TAG to mistype). Builds `sage-is/ai-ui:X.Y.Z`,
# smokes it natively, then builds + smokes the amd64 variant via Rosetta.
# Poka-yoke: operator can't smoke against the wrong tag, can't forget
# either arch, can't skip the rebuild before push. surface_budget runs here
# too (Alexander, 2026-11-03): in gauntlet_full alone it let the SPA floor
# creep 539 kB for a quarter before anyone ran it.
#
# Use this AS the last step before `make ship`.
release_smoke:  # Release gate: version checks + native and amd64 smoke
	$(AMD64_PREFLIGHT)
	@case "$(GIT_BRANCH)" in \
	  release/*|hotfix/*) ;; \
	  *) echo "ERROR: release_smoke must run from a release/X.Y.Z or hotfix/X.Y.Z branch."; \
	     echo "       current branch: $(GIT_BRANCH)"; \
	     echo "       Run 'make patch_release' (or minor_release / major_release / hotfix) first."; \
	     exit 1;; \
	esac
	@if [ -z "$(RELEASE_VERSION)" ]; then \
	  echo "ERROR: RELEASE_VERSION empty despite being on a release/* branch."; \
	  echo "       Branch name parse failed? GIT_BRANCH=$(GIT_BRANCH)"; \
	  exit 1; \
	fi
	@if ! git diff --quiet HEAD; then \
	  echo "ERROR: working tree has uncommitted changes."; \
	  echo "       release_smoke must validate what release_finish will tag,"; \
	  echo "       and release_finish only pushes what's committed."; \
	  git status --short; \
	  exit 1; \
	fi
	@PKG_VER=$$(python3 -c "import json; print(json.load(open('app/package.json'))['version'])" 2>/dev/null); \
	 if [ "$$PKG_VER" != "$(RELEASE_VERSION)" ]; then \
	  echo "ERROR: app/package.json version is $$PKG_VER but RELEASE_VERSION is $(RELEASE_VERSION)."; \
	  echo "       Run 'make bump_release_version' first."; \
	  exit 1; \
	fi
	@echo ""
	@echo "=== release_smoke for $(RELEASE_VERSION) ==="
	@echo "  branch: $(GIT_BRANCH)"
	@echo "  tag:    $(IMAGE_NAME):$(RELEASE_VERSION)"
	@echo ""
	@$(MAKE) it_build IMAGE_TAG=$(RELEASE_VERSION)
	@$(MAKE) wizard_smoke IMAGE_TAG=$(RELEASE_VERSION)
	@$(MAKE) surface_budget IMAGE_TAG=$(RELEASE_VERSION)
	@$(MAKE) cross_smoke IMAGE_TAG=$(RELEASE_VERSION)
	@echo ""
	@echo "=== $(RELEASE_VERSION) smoke-clean on native arch + linux/amd64 ==="
	@echo "    Next: prove the upgrade path on a copy of a production snapshot —"
	@echo "            make upgrade_gate            # gates $(IMAGE_NAME):$(RELEASE_VERSION) (tag inferred; override with IMAGE_TAG=X.Y.Z)"
	@echo "          then deploy to staging, verify, then 'make ship'."
	@$(NOTIFY_DONE)

# Fresh DB smoke test — verifies clean schema creation from scratch.
test_db_fresh:
	@echo "=== Fresh DB Smoke Test ==="
	@TMPDIR=$$(mktemp -d "$(AI_UI_TMP)/db-test.XXXXXX") && \
	echo "Testing fresh schema creation against $(IMAGE_NAME):$(IMAGE_TAG)..." && \
	$(CONTAINER_RUNTIME) run --rm \
		-v "$$TMPDIR:/app/backend/data" \
		-v $(ENV_FILE) \
		--add-host=host.docker.internal:host-gateway \
		--name $(DB_TEST_CONTAINER)-fresh \
		$(IMAGE_NAME):$(IMAGE_TAG) \
		bash -c '. /app/.env 2>/dev/null; [ -z "$$WEBUI_SECRET_KEY" ] && export WEBUI_SECRET_KEY=db-upgrade-test; cd /app/backend && timeout 60 python -c "from sage_is_ai.config import run_migrations; print(\"Fresh DB OK\")"' \
	&& echo "Fresh DB test PASSED ✓" \
	|| { echo "Fresh DB test FAILED ✗"; rm -rf "$$TMPDIR"; exit 1; }; \
	rm -rf "$$TMPDIR"

# Log in to the GitHub Container Registry (GHCR) via the gh CLI. Requires the
# write:packages scope.
ghcr_login:
	@echo "=== Logging into GHCR via gh CLI ==="
	@scripts/gates/docker-preflight.sh creds
	@gh auth status >/dev/null 2>&1 || { echo "Error: gh CLI not authenticated. Run: gh auth login"; exit 1; }
	@gh auth token | docker login ghcr.io -u $$(gh api user -q .login) --password-stdin
	@echo "Logged into ghcr.io as $$(gh api user -q .login)"
	@echo ""
	@echo "If push is denied, ensure your token has write:packages scope:"
	@echo "  gh auth refresh -s write:packages"

# Ensure builder target
#
# `create --use` only selects the builder on the run that CREATES it. Once it
# exists, a bare create-or-nothing leaves whatever builder is currently selected
# in charge — so multi-arch builds silently ran on the docker driver instead.
# Select it unconditionally, every time.
# A buildx builder remembers the context it was made in. One name per context
# keeps Docker Desktop's builder off Colima and Colima's off Docker Desktop.
# A dockerd on the containerd image store (the Colima build VM's) builds
# multi-platform itself and reaches Rosetta through binfmt, so there the
# context's own builder is the one. A docker-container builder on that VM lists
# no linux/amd64 and runs amd64 steps under its bundled QEMU, where esbuild dies
# with `fatal error: lfstack.push` (3.2.1, 2026-10-24).
ensure_builder:
	$(BUILDX_PREFLIGHT)
	@ctx=$$(docker context show); \
	if docker info --format '{{json .DriverStatus}}' 2>/dev/null | grep -q io.containerd.snapshotter; then \
		docker buildx use "$$ctx"; \
	else \
		b=multi-arch-builder-$$ctx; \
		docker buildx inspect $$b >/dev/null 2>&1 || docker buildx create --name $$b; \
		docker buildx use $$b; \
	fi

# Multi-architecture build+push helper
# Builds amd64 and arm64, creates manifest list, and pushes in one step.
# Replaces the old per-arch build → docker manifest create → push pattern
# which broke with buildx v0.10+ (provenance attestation wraps every push
# in a manifest list, and docker manifest create rejects manifest-list sources).
#
# The cache wipe is OPT-IN (CLEAN_BUILD=1). It used to run unconditionally, which
# forced every release build to re-download all ~940 npm tarballs on both arches
# at once — one registry hiccup then cost a full cold rebuild. It burned 3.1.0
# on "Fail extracting tarball for mermaid". Keep the escape hatch, lose the tax.
# PRIVATE (leading underscore, no # comment, so `make help` cannot list it).
# Pushes a multi-arch image to a public registry. Reached through `make ship`.
#
# The Docker Hub twin and the build-both-registries target that used to sit here
# are gone: nothing called either, REGISTRY already defaults to ghcr.io/sage-is,
# and every extra publishing door is a door somebody can take by mistake.
# Poka-yoke: build the release from its TAG, in a throwaway worktree, never
# from the working tree. finish_flow ends on develop, so `.` would be develop's
# files and `git rev-parse HEAD` develop's commit: 3.1.0 shipped 7 files off
# its tag that way, and 2.3.0 before it. The trap removes the worktree on any
# exit, so a build that fails part-way can simply be run again.
_it_build_multi_arch_push_GHCR: ghcr_login
	$(AMD64_PREFLIGHT)
	@[ -z "$(CLEAN_BUILD)" ] || make it_clean
	@make ensure_builder
	@# The trap cds out first: the build runs INSIDE the worktree, and deleting the shell's
	@# own cwd made 'git worktree prune' exit 128 after a good push (3.2.0, 2026-09-27).
	@# Each platform builds alone into the cache first: two `vite build`s at once, about
	@# 4.6 GB each, ran the 10 GiB build VM out of memory (3.2.1). The push then reads the cache.
	@set -e; tag="v$(IMAGE_TAG)"; \
	git rev-parse -q --verify "refs/tags/$$tag" >/dev/null || { echo "  FAIL  no tag $$tag to build from"; exit 1; }; \
	rev=$$(git rev-list -n1 "$$tag"); \
	wt=$$(mktemp -d "$${TMPDIR:-/tmp}/ai-ui-$$tag.XXXXXX"); \
	trap 'cd "$(CURDIR)"; git worktree remove --force "$$wt" >/dev/null 2>&1 || true; rm -rf "$$wt"; git worktree prune' EXIT; \
	git worktree add --detach "$$wt" "$$tag" >/dev/null; \
	echo "Building $$tag ($$rev) multi-arch from $$wt and pushing to GHCR"; \
	cd "$$wt"; \
	for p in linux/arm64 linux/amd64; do \
		echo "Building $$p alone into the cache"; \
		docker buildx build --platform $$p --output type=cacheonly . || exit 1; \
	done; \
	docker buildx build --platform linux/amd64,linux/arm64 \
		--label org.opencontainers.image.revision=$$rev $(OCI_LABELS_BASE) \
		-t $(GHCR_IMAGE_NAME):$(IMAGE_TAG) -t $(GHCR_IMAGE_NAME):latest --push .
	@echo "Completed GHCR multi-arch push for version $(IMAGE_TAG)"

# Poka-yoke: after the push, prove the GHCR image is PRESENT (not a 404) and a
# real multi-arch (amd64+arm64) index — so a missing/single-arch push fails the
# release here, not later at CapRover. Verifies both pushed tags.
verify_ghcr_manifest:  # Assert the pushed GHCR image is a present, multi-arch (amd64+arm64) index
	@scripts/verify-image-manifest.sh $(GHCR_IMAGE_NAME):$(IMAGE_TAG) $(GHCR_IMAGE_NAME):latest

# Prove the manifest guard's logic against known public images (no push needed)
manifest_verify_fixture:  # Fixture: exercise verify-image-manifest.sh (good/single-arch/absent)
	@scripts/smoke/manifest-verify-fixture.sh

# Gate: on the tag path, every reasoning block closes and no end tag leaks into
# the answer: mismatched, uppercase and spaced closes, a pre-filled opener, an
# orphan close after a closed block, a tag inside a code fence. Imports the real
# handler, so it runs in the image like its siblings.
reasoning_tag_fixture: it_build  # Fixture: reasoning blocks that swallow or leak the answer
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/reasoning-tag-fixture.py

# Gate: a stream may never end with a content block left open, and the answer
# may never be sealed inside one. Drives the shipped finalize_content_blocks
# against block lists shaped as the streaming loop leaves them. Deterministic on
# purpose — the trigger in the wild is model compliance variance.
#
# `it_build` is declared here, and on every other target below that mounts into
# $(IMAGE_NAME):$(IMAGE_TAG), because the dependency is REAL and Make should
# know it. It was implicit before, satisfied only by list position: these ran
# 8th-12th in gauntlet_full while `gauntlet` — which calls it_build — ran 13th,
# so a clean machine died at the 8th with a missing image. Reordering the list
# would have fixed that one instance and left the trap armed for the next target
# added in the wrong place. `it_build` is phony, so gauntlet_full still builds
# exactly once and position stops mattering for good.
reasoning_finalizer_fixture: it_build  # Fixture: no content block left open at end of stream
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/reasoning-finalizer-fixture.py

# First test of tool-call accumulation anywhere in the tree — no oracle golden
# carries a tool_calls delta.
tool_call_accumulator_fixture: it_build  # Fixture: streamed tool-call deltas merge by index
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/tool-call-accumulator-fixture.py

# Covers the two regions the oracle goldens never execute: the tool_calls branch
# (no golden carries a tool_calls delta) and the whole raw=True axis (no golden
# sets features.code_interpreter, and the code-interpreter continuation is the
# only raw=True call site). The golden deliberately freezes the raw tool-call
# hole from the bug ledger; it goes red the day that fix lands.
serialize_blocks_fixture: it_build  # Fixture: block renderer byte-identical across every block shape
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/serialize-blocks-fixture.py

serialize_blocks_fixture_update: it_build  # Re-record the block-renderer golden (intentional changes only)
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/serialize-blocks-fixture.py --update

serialize_blocks_fixture_teeth: it_build  # Prove the block-renderer fixture can fail
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/serialize-blocks-fixture.py --teeth

# Gate: the chat path may get simpler, never more tangled.
#
# Asserts six structural ceilings that only ratchet DOWN — largest function,
# nesting depth, lines at 6+ levels, `nonlocal` count, commented-out code, and
# silent `except: pass` — plus zero citation rot in the charts and bug ledger.
# Baseline recorded 2026-08-04, before any restructuring commit, so the effort
# has a number to beat rather than a memory to argue with.
#
# Runs on the host: no image, no container. A gate that needs a build gets
# skipped locally and only fails in CI, long after the commit that broke it.
# These call measure.py directly rather than through run-gate.sh. The wrapper is
# a convenience for running the gate by path from any directory; make already
# runs from the repo root, so depending on it here would only add a second file
# that must exist for gauntlet_full to work.
chat_path_structure:  # Gate: chat-path structure ceilings + citation rot
	@python3 scripts/gates/chat-path-structure/measure.py

# Lower the ceilings to what the code achieves right now. Run this in the same
# commit as the refactor that earned it, never on its own.
chat_path_structure_tighten:  # Ratchet the chat-path ceilings down to today's numbers
	@python3 scripts/gates/chat-path-structure/measure.py --tighten

# Where did the fences move to? Report only, nothing is rewritten. Turns a stale
# citation from an afternoon of line-hunting into a lookup table.
chat_path_structure_relocate:  # Report where each chat-path fence moved to
	@python3 scripts/gates/chat-path-structure/measure.py --relocate

# Prove every detector fires on a sample built to trip it.
chat_path_structure_teeth:  # Prove the structure ratchet can fail
	@python3 scripts/gates/chat-path-structure/measure.py --self-test

# Markdown prose hygiene: authored .md must be one line per paragraph, no stray
# unicode spaces. The checker is the machine-local ~/bin/mdprose, so this target
# skips (does not fail) when it is absent — e.g. inside Docker or CI. To make it
# a hard gate in gauntlet_full, vendor the script into scripts/gates/ first.
md_prose:  # Gate: authored markdown is normalized (skips if mdprose absent)
	@if command -v mdprose >/dev/null 2>&1; then \
		mdprose check . ; \
	else \
		echo "md_prose: mdprose not on PATH — skipped (install ~/bin/mdprose)" ; \
	fi

md_prose_fix:  # Fold hard-wrapped paragraphs in authored markdown (writes files)
	@mdprose fix .

# The Sprig capability reference is emitted from the catalog and the three
# dispatch fan-outs, never hand-written. Same host-only discipline as the
# ratchet above: it parses source with ast and imports nothing, because
# importing the supervisor pulls config.py, and config.py runs migrations.
sprig_capabilities:  # Rewrite docs/sprigs/capabilities.md from the code
	@python3 scripts/gates/sprig-capabilities/generate.py

# Gate: the reference still describes the code. Fails with a diff when a
# capability is added, a dispatch changes what it writes, or a prune reset is
# forgotten — the last of which is otherwise silent until a user hits it.
sprig_capabilities_check:  # Gate: capability reference matches the code
	@python3 scripts/gates/sprig-capabilities/generate.py --check

sprig_capabilities_teeth:  # Prove the capability gate can fail
	@python3 scripts/gates/sprig-capabilities/generate.py --self-test

# Startr Swap is written to be published for other projects, including static
# sites. That claim decays the first time somebody reaches for `/pages/` to fix
# a bug: it still works here and silently stops working anywhere else.
startr_swap_check:  # Gate: the swap library names nothing in this application
	@python3 scripts/gates/startr-swap/check.py --check

startr_swap_teeth:  # Prove the swap-library gate can fail
	@python3 scripts/gates/startr-swap/check.py --self-test

# Release-time only. The reference is generated and gated HERE, where it can see
# the catalog it describes. The spec gets a FOLD, not a copy: a vocabulary view
# spliced into v1.md's reserved-prefix section, listing which reservations ship,
# which shipped names are unreserved, and which reservations are still empty.
#
# Deliberately not the whole reference. The spec states a contract; prune gaps
# and config field names are implementation status and stay on this side. Both
# halves of the comparison are derived — the reserved prefixes are read out of
# v1.md itself — so adding a reservation there corrects the delta on the next
# publish, with nothing to maintain by hand in either repo.
SPRIG_SPEC_DIR ?= ../BONSAI/sprig-spec
sprig_capabilities_publish:  # Fold the capability vocabulary into the Sprig spec
	@test -f "$(SPRIG_SPEC_DIR)/v1.md" || { \
	  echo "sprig-capabilities: $(SPRIG_SPEC_DIR)/v1.md not found."; \
	  echo "Set SPRIG_SPEC_DIR=<path> or check the spec repo out beside this one."; \
	  exit 1; }
	@python3 scripts/gates/sprig-capabilities/generate.py
	@python3 scripts/gates/sprig-capabilities/generate.py --check
	@python3 scripts/gates/sprig-capabilities/generate.py \
	  --publish-spec "$(SPRIG_SPEC_DIR)/v1.md"

# Gate: the chat path emits what it emitted yesterday.
#
# Replays recorded upstream SSE streams through the real process_chat_response
# and diffs the whole ordered transcript — every socket event and every DB write,
# in call order — against a golden file. This is the oracle the chat-path chart's
# behaviour freeze depends on: without it, "the same bytes on the wire" is a
# promise nobody can check.
#
# A red run means the chat path changed. If the change was deliberate, re-record
# with `make chat_response_oracle_update` and READ the golden diff before
# committing it — that diff is the behaviour change, stated in full.
chat_response_oracle: it_build  # Gate: replayed chat streams emit byte-identical transcripts
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/chat-response-oracle.py

# Re-record the goldens. Only after an INTENTIONAL behaviour change, and the
# resulting diff belongs in the commit message.
chat_response_oracle_update: it_build  # Re-record the chat-path goldens (intentional changes only)
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:rw" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/chat-response-oracle.py --update

# Prove the gate can fail. Disables finalize_content_blocks in memory and
# asserts the transcript moves, then asserts it moves back. A gate nobody has
# seen fail is a gate nobody should trust.
chat_response_oracle_teeth: it_build  # Prove the chat-path oracle fails when behaviour changes
	@$(CONTAINER_RUNTIME) run --rm -e WEBUI_SECRET_KEY=fixture \
	  -v "$$(pwd)/app/backend/sage_is_ai:/app/backend/sage_is_ai:ro" \
	  -v "$$(pwd)/scripts:/scripts:ro" --entrypoint python3 \
	  $(IMAGE_NAME):$(IMAGE_TAG) /scripts/smoke/chat-response-oracle.py \
	  --self-test --case reasoning-field-no-end-tag

# Park a finished or dormant chart: move it under charts/_archive/ (excluded in
# .todoscope-exclude.csv, so its cards leave the kanban board) and prepend a
# stub the operator fills in. Refuses to clobber an existing archive entry.
#
# The stub is the point. An archived chart that does not say why it stopped
# cannot be told apart from an abandoned one, and the next reader either redoes
# settled work or trusts something that was never finished.
chart_archive:  # Archive a chart: make chart_archive CHART=<name>
	@test -n "$(CHART)" || { echo "usage: make chart_archive CHART=<name>"; \
	  echo "available:"; find charts -mindepth 2 -maxdepth 2 -name TODO.md -not -path 'charts/_archive/*' \
	    | sed 's|charts/||; s|/TODO.md||; s|^|  |'; exit 1; }
	@test -d "charts/$(CHART)" || { echo "no such chart: charts/$(CHART)"; exit 1; }
	@test ! -e "charts/_archive/$(CHART)" || { echo "already archived: charts/_archive/$(CHART)"; exit 1; }
	@mkdir -p charts/_archive
	@mv "charts/$(CHART)" "charts/_archive/$(CHART)"
	@printf '> **Archived %s.** Finished or parked: FILL IN.\n> Shipped: FILL IN (commit or decision record).\n> Left open: FILL IN, and whether anyone should care.\n\n' "$$(date +%Y-%m-%d)" \
	  | cat - "charts/_archive/$(CHART)/TODO.md" > "charts/_archive/$(CHART)/TODO.md.tmp"
	@mv "charts/_archive/$(CHART)/TODO.md.tmp" "charts/_archive/$(CHART)/TODO.md"
	@echo "archived -> charts/_archive/$(CHART)/TODO.md"
	@echo "NOW: fill in the three FILL IN lines at the top, or the archive says nothing."

# ONE WRITER, ONE FILE. The version used to live in five places: the git tag,
# app/package.json, a `# v3.1.0` heading in README.md, SERVER_TAG in
# distribution.env, and a CHANGELOG heading. Three writers and a human kept them
# in step, and release_smoke inspected two of the five for agreement — a check
# standing guard over a redundancy that did not need to exist.
#
# app/pyproject.toml already showed the way: `dynamic = ["version"]`, read out of
# package.json by hatch. Zero writers, cannot drift. The README heading now works
# the same way, as a shields badge reading origin's tags, so this target no
# longer touches README.md.
#
# The README rewrite was deleted in the SAME change as the heading, deliberately.
# Removing a copy while leaving its writer behind leaves a writer that silently
# no-ops: `re.sub` with no match returns its input unchanged and the recipe
# writes the file back identical — no error, no exit code, and the writer goes on
# claiming to maintain something that is gone.
bump_release_version:  # Write RELEASE_VERSION into app/package.json and SERVER_TAG
	@if [ -z "$(RELEASE_VERSION)" ]; then \
		echo "Error: RELEASE_VERSION not defined. Are you on a release/ branch?"; \
		exit 1; \
	fi
	@echo "Bumping version to $(RELEASE_VERSION)..."
	@python3 -c "import json; f='app/package.json'; d=json.load(open(f)); d['version']='$(RELEASE_VERSION)'.lstrip('v'); json.dump(d, open(f,'w'), indent='\t'); f2=open(f,'a'); f2.write('\n'); f2.close(); print(f'Updated {f}')"
	@# The tag must carry its own pin: brew installs ai-ui from the tag's tarball and
	@# refuses a distribution.env that names another server. 3.2.1's tag still named
	@# 3.2.0, because the pin came after the tag. The pin after the push now finds it set.
	@$(MAKE) -s _pin_server_tag IMAGE_TAG=$(patsubst v%,%,$(RELEASE_VERSION))
	@echo "Version bumped to $(RELEASE_VERSION)"

# WAHA (WhatsApp HTTP API) for Messaging Bridges
WAHA_PORT ?= 3000
WAHA_CONTAINER_NAME ?= sage-waha
WAHA_IMAGE ?= devlikeapro/waha
WAHA_API_KEY ?=
WAHA_DASHBOARD_USER ?= admin
WAHA_DASHBOARD_PASSWORD ?= admin

waha_start:
	@echo "Starting WAHA (WhatsApp HTTP API) on port $(WAHA_PORT)..."
	$(CONTAINER_RUNTIME) run -d --rm \
		--name $(WAHA_CONTAINER_NAME) \
		-p $(WAHA_PORT):3000 \
		$(if $(WAHA_API_KEY),-e WHATSAPP_API_KEY=$(WAHA_API_KEY),) \
		-e WAHA_DASHBOARD_ENABLED=true \
		-e WAHA_DASHBOARD_USERNAME=$(WAHA_DASHBOARD_USER) \
		-e WAHA_DASHBOARD_PASSWORD=$(WAHA_DASHBOARD_PASSWORD) \
		$(WAHA_IMAGE)
	@echo ""
	@echo "WAHA is running:"
	@echo "  API:       http://localhost:$(WAHA_PORT)/api/"
	@echo "  Dashboard: http://localhost:$(WAHA_PORT)/dashboard"
	@echo "  Swagger:   http://localhost:$(WAHA_PORT)/api/docs"
	@echo ""
	@echo "Configure your Sage bridge with:"
	@echo "  WAHA API URL: http://host.docker.internal:$(WAHA_PORT)"
	@echo "  (use http://localhost:$(WAHA_PORT) if Sage is not in Docker)"

waha_stop:
	@echo "Stopping WAHA..."
	$(CONTAINER_RUNTIME) stop $(WAHA_CONTAINER_NAME) || true
	@echo "WAHA stopped"

waha_logs:
	$(CONTAINER_RUNTIME) logs -f $(WAHA_CONTAINER_NAME)

waha_status:
	@$(CONTAINER_RUNTIME) inspect --format='{{.State.Status}}' $(WAHA_CONTAINER_NAME) 2>/dev/null || echo "WAHA container is not running"

# signal-cli-rest-api for Signal Messaging Bridge
SIGNAL_PORT ?= 8081
SIGNAL_CONTAINER_NAME ?= sage-signal
SIGNAL_IMAGE ?= bbernhard/signal-cli-rest-api
SIGNAL_DATA_DIR ?= $(HOME)/.local/share/signal-cli-sage

signal_start:
	@echo "Starting signal-cli-rest-api on port $(SIGNAL_PORT)..."
	@mkdir -p $(SIGNAL_DATA_DIR)
	$(CONTAINER_RUNTIME) run -d --rm \
		--name $(SIGNAL_CONTAINER_NAME) \
		-p $(SIGNAL_PORT):8080 \
		-v $(SIGNAL_DATA_DIR):/home/.local/share/signal-cli \
		-e 'MODE=json-rpc' \
		$(SIGNAL_IMAGE)
	@echo ""
	@echo "signal-cli-rest-api is running:"
	@echo "  API:     http://localhost:$(SIGNAL_PORT)"
	@echo "  Swagger: http://localhost:$(SIGNAL_PORT)/v1/about"
	@echo ""
	@echo "Next steps:"
	@echo "  1. Register a number or link a device:"
	@echo "     Link:     open http://localhost:$(SIGNAL_PORT)/v1/qrcodelink?device_name=sage-bridge"
	@echo "     Register: curl -X POST http://localhost:$(SIGNAL_PORT)/v1/register/+1234567890"
	@echo "  2. Configure your Sage bridge with:"
	@echo "     API URL: http://host.docker.internal:$(SIGNAL_PORT)"
	@echo "     (use http://localhost:$(SIGNAL_PORT) if Sage is not in Docker)"

signal_stop:
	@echo "Stopping signal-cli-rest-api..."
	$(CONTAINER_RUNTIME) stop $(SIGNAL_CONTAINER_NAME) || true
	@echo "signal-cli-rest-api stopped"

signal_logs:
	$(CONTAINER_RUNTIME) logs -f $(SIGNAL_CONTAINER_NAME)

signal_status:
	@$(CONTAINER_RUNTIME) inspect --format='{{.State.Status}}' $(SIGNAL_CONTAINER_NAME) 2>/dev/null || echo "signal-cli-rest-api container is not running"

# ---------------------------------------------------------------------------
# Dependency Management (bun — runs inside Docker)
# ---------------------------------------------------------------------------
# All npm/bun operations happen inside a container. No local Node.js needed.
#   make bun_install  — regenerate bun.lock from package.json
#   make bun_add PKG=<name>  — add a package and update lockfile
#   make bun_run CMD=<cmd>   — run an arbitrary bun command in the app dir

BUN_IMAGE ?= oven/bun:1-debian
BUN_RUN   := $(CONTAINER_RUNTIME) run --rm -v "$$(pwd)/app:/app" -w /app $(BUN_IMAGE)

# bun_install: Regenerate bun.lock from package.json (after editing versions).
bun_install:
	$(BUN_RUN) bun install

# bun_add: Add or upgrade a package. Usage: make bun_add PKG="socket.io-client@^4.8.3"
bun_add:
	@[ -n "$(PKG)" ] || { echo "Usage: make bun_add PKG=<package>"; exit 1; }
	$(BUN_RUN) bun add $(PKG)

# bun_run: Run an arbitrary bun command. Usage: make bun_run CMD="outdated"
bun_run:
	@[ -n "$(CMD)" ] || { echo "Usage: make bun_run CMD=<command>"; exit 1; }
	$(BUN_RUN) bun $(CMD)

# ===========================================================================
# Developer Setup & Security Scanning (CI)
# ===========================================================================
# All scanning tools run 100% locally with no cloud endpoints.
# Tools: gitleaks (secrets), semgrep/opengrep (static application security
#        testing, or SAST), bandit (Python SAST), trivy (dependency and
#        container vulnerabilities).
#
# Workflow:
#   make install_dev     — one-time setup: install tools + git hooks
#   make scan            — run all security scans (safe anytime, no build needed)
#   make scan_container  — scan a built container image (run after make it_build)
#   make lint            — run all linters (eslint, prettier, black)
# ===========================================================================

# install_dev: Install all security/dev tools and wire up pre-commit git hooks.
# Homebrew is the universal package manager — works on macOS, Linux, and WSL.
# If brew isn't installed, we install it first, then use it for everything.
install_dev:  # Install the dev toolchain and wire the git hooks
	@echo "=== Installing security & dev tools ==="
	@echo ""
	@# --- Ensure Homebrew is available (macOS, Linux, WSL) ---
	@if ! command -v brew >/dev/null 2>&1; then \
		echo "Homebrew not found — installing (https://brew.sh)..."; \
		echo ""; \
		/bin/bash -c "$$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"; \
		echo ""; \
		echo "NOTE: You may need to restart your shell or run the commands"; \
		echo "      printed above to add brew to your PATH, then re-run:"; \
		echo "      make install_dev"; \
		echo ""; \
	fi
	@# --- All tools via brew (single package manager, DRY) ---
	@echo "Installing tools via Homebrew..."
	brew install gitleaks trivy semgrep pre-commit librsvg
	@# bandit is Python-only, not in brew — install via pip
	@echo ""
	@echo "Installing bandit (Python SAST)..."
	pip install --user bandit
	@echo ""
	@# --- Wire up pre-commit git hooks ---
	@$(MAKE) install_hooks
	@echo ""
	@echo "Done. Verify with: make scan"

# install_hooks: Wire pre-commit framework hooks for all stages we use.
# Idempotent — re-running is safe and overwrites any existing stub.
#
# Stages installed:
#   pre-commit      gitleaks, bandit, codespell, hygiene, audit-deps,
#                   block-outreach-drafts, distribution-chain-verify
#   pre-push        scan-tree (whole-tree private-data gitleaks pass),
#                   gauntlet-fast
#   post-checkout   nothing today
#   post-merge      nothing today
#   post-rewrite    nothing today
#
# The last three stages are still installed and carry no hook. They held
# distribution-chain-heal, which went when the hardlink chain did — see the
# distribution.env section at the foot of this file. .pre-commit-config.yaml
# is the list of record, and this summary can fall behind it.
install_hooks:  # Wire the pre-commit hooks, all five stages
	@command -v pre-commit >/dev/null 2>&1 || { \
		echo "ERROR: pre-commit not installed. Run: make install_dev"; \
		exit 1; \
	}
	@echo "Installing pre-commit hooks (commit + push + checkout + merge + rewrite stages)..."
	pre-commit install
	pre-commit install --hook-type pre-push
	pre-commit install --hook-type post-checkout
	pre-commit install --hook-type post-merge
	pre-commit install --hook-type post-rewrite
	@echo "Hooks wired."

# ---------------------------------------------------------------------------
# Security Scanning Targets
# ---------------------------------------------------------------------------

# scan: Run all security scans (secrets + SAST + dependency).
# Does NOT include scan_container (requires a built image) or scan_dast (future).
scan: scan_secrets scan_sast scan_deps  # Scan manifests: secrets, SAST, dependencies
	@echo ""
	@echo "=== All scans complete ==="

# scan_secrets: Detect accidentally committed secrets, API keys, tokens.
# Uses gitleaks against the full git history. Config: .gitleaks.toml
scan_secrets:
	$(call require_tool,GITLEAKS,gitleaks)
	@echo "=== Secrets scan (gitleaks) ==="
	$(GITLEAKS) detect --source . --config .gitleaks.toml --verbose

# scan_tree: Private-data scan of the tracked tree at HEAD. Scans a `git archive`
# (only tracked files — no node_modules to trudge through, no history noise), so
# it is fast enough for the pre-push hook. Full-history auditing stays in
# scan_secrets; the commit-stage gitleaks hook covers the staged diff.
scan_tree:  # Private-data scan of the tracked tree (pre-push hook)
	$(call require_tool,GITLEAKS,gitleaks)
	@echo "=== Private-data scan: tracked tree at HEAD (gitleaks) ==="
	@tmp=$$(mktemp -d); \
	git archive HEAD | tar -x -C "$$tmp"; \
	$(GITLEAKS) detect --no-git --source "$$tmp" --config .gitleaks.toml --verbose; \
	rc=$$?; rm -rf "$$tmp"; exit $$rc

# scan_sast: Static Application Security Testing.
# - semgrep/opengrep: JS/TS/Svelte frontend + Python backend (offline rules in .semgrep/)
# - bandit: Python-specific security checks (config: .bandit.yaml)
scan_sast:
	$(call require_tool,SEMGREP,semgrep/opengrep)
	$(call require_tool,BANDIT,bandit)
	@echo "=== SAST: JS/TS/Svelte (semgrep) ==="
	$(SEMGREP) scan --config .semgrep/ --include="*.js" --include="*.ts" --include="*.svelte" app/src/
	@echo ""
	@echo "=== SAST: Python (bandit) ==="
	$(BANDIT) -r app/backend/sage_is_ai/ -c .bandit.yaml -ll
	@echo ""
	@echo "=== SAST: Python (semgrep) ==="
	$(SEMGREP) scan --config .semgrep/ --include="*.py" app/backend/sage_is_ai/

# scan_deps: Scan lockfiles/requirements for known vulnerabilities (CVEs).
# Targets specific manifest files — does NOT crawl node_modules.
scan_deps:
	$(call require_tool,TRIVY,trivy)
	@echo "=== Dependency scan: Python (trivy) ==="
	$(TRIVY) fs --scanners vuln app/backend/requirements.txt
	@echo ""
	@echo "=== Dependency scan: Node (trivy) ==="
	$(TRIVY) fs --scanners vuln app/bun.lock

# scan_container: Scan a built container image for OS-level & library vulnerabilities.
#
# Deliberately NOT a member of `scan`. `scan` reads manifests and answers "is
# there a newer safe version of something we declare"; this reads the artifact
# and answers "what is actually inside the thing we ship". Those are different
# questions, and the gap between them is where this repo's real exposure has
# been sitting: 136 of 194 Dependabot alerts are filed against app/pyproject.toml,
# which is pip-installed nowhere, while pypdf==4.3.1 ships inside a sprig closure
# pinned in a shell script no manifest scanner will ever read. Adding this to
# `scan` would also make a documented manifest-level check require a build.
# It belongs in gauntlet_full, which builds an image anyway.
scan_container: it_build  # Gate: trivy over the BUILT image (HIGH/CRITICAL)
	$(call require_tool,TRIVY,trivy)
	@echo "=== Container image scan (trivy) ==="
	@# trivy reads DOCKER_HOST, not docker's context: Colima has no /var/run/docker.sock.
	DOCKER_HOST=$$(docker context inspect -f '{{.Endpoints.docker.Host}}') $(TRIVY) image --severity HIGH,CRITICAL $(IMAGE_NAME):$(IMAGE_TAG)

# scan_dast: Dynamic Application Security Testing (STUB — future TODO).
# Requires a running staging environment. See TODO.md for the full plan:
# staging CapRover + Selenium/SikuliX regression + OWASP ZAP proxy.
scan_dast:
	@echo "=== DAST scan ==="
	@echo "[STUB] DAST scanning requires a running staging environment."
	@echo "TODO: staging CapRover + Selenium/SikuliX + OWASP ZAP proxy."
	@echo "See TODO.md for the full plan."

# trivy_db_update: Pre-cache the Trivy vulnerability database for offline use.
# After running this, scans work offline with: TRIVY_SKIP_DB_UPDATE=true make scan_deps
trivy_db_update:
	$(call require_tool,TRIVY,trivy)
	@echo "Downloading/updating Trivy vulnerability database..."
	$(TRIVY) image --download-db-only
	@echo "DB cached at: ~/.cache/trivy/db/"
	@echo "For offline scans: TRIVY_SKIP_DB_UPDATE=true make scan_deps"

# ---------------------------------------------------------------------------
# Linting (CI)
# ---------------------------------------------------------------------------
# `lint`, defined at the foot of this section, is the rollup: the gates below,
# then the frontend lint scripts from app/package.json. It complements the
# per-tool bun scripts rather than replacing them. black is not in it — ruff
# format replaced it as the format gate on 2026-08-17.

# docs_gate — a doc that names a make target which does not exist fails here.
# Added 2026-08-02 after a scripted diff found in seconds what months of reading
# had missed: five phantom `make test_*` commands in a Testing Standards section
# describing a DJANGO project (this is FastAPI), and three claims that
# `try_sage_stop` already existed. It never did.
# Extended 2026-08-12 to scan document trees OUTSIDE the repo — agent memory
# stores, notes vaults, sibling checkouts. They issue instructions the same way
# a runbook does and rot the same way, with nobody reviewing them: one such file
# was still saying "release with `make release_and_push_GHCR`" days after that
# door was made private, and it was found by hand. Which trees exist is data,
# in scripts/gates/docs-targets.roots, not logic in the gate. An absent root is
# announced and skipped, so a fresh clone still runs.
docs_gate:  # Gate: every `make X` named in a scanned document exists
	@scripts/gates/docs-targets.sh

# brew_notability — where AI-UI stands against homebrew-core's notability bars:
# 75 stars, 30 forks or 30 watchers, and three times that for a self-submission.
# One metric is enough. Read-only: one `gh api` call, nothing is changed.
brew_notability:  ## Print AI-UI's stars, forks and watchers against homebrew-core's bars
	@gh api "repos/$(GIT_REPO_SLUG)" --jq '"stars \(.stargazers_count), forks \(.forks_count), watchers \(.subscribers_count); self-submission needs 225 stars, 90 forks or 90 watchers (75/30/30 when someone else submits)"'

# social_cards — rebuild the 1280x640 PNG beside each card SVG in docs/art/social.
# The SVG is the source: edit it by hand or in Inkscape, then run this.
social_cards:  ## Rebuild the social preview PNGs from their SVGs (docs/art/social)
	$(call require_tool,RSVG,rsvg-convert)
	@for svg in docs/art/social/*.svg; do \
		$(RSVG) -w 1280 -h 640 "$$svg" -o "$${svg%.svg}.png" && echo "  $${svg%.svg}.png"; \
	done

docs_gate_teeth:  # Prove the doc-target gate can fail
	@scripts/gates/docs-targets.sh --self-test

# board_cites — no new `TODO.md:NNN` cites outside the board: a board line number
# moves on every pass, so cite the card's bold title. The ceiling only falls.
board_cites:  # Gate: TODO.md line citations stay at or under today's count
	@scripts/gates/board-cites.sh

board_cites_teeth:  # Prove the board-cite gate can fail
	@scripts/gates/board-cites.sh --self-test

# startr_props_check — a misspelt inline prop on a server-rendered page is
# silent (`--opacity` set nothing; the kit reads `--op`). Every prop a page sets
# must be one the vendored kit or the pages' own CSS reads.
startr_props_check:  # Gate: no page sets a startr.style prop that nothing reads
	@python3 scripts/gates/startr-props.py

# tracked_size — no new tracked file over 1 MB; the twelve the repo carries are
# listed in the script, each at its size on 2026-11-03 (Rootstock "Repo weight").
tracked_size:  # Gate: no new tracked file over 1 MB
	@python3 scripts/gates/tracked-size.py

tracked_size_teeth:  # Prove the tracked-size gate can fail
	@python3 scripts/gates/tracked-size.py --self-test

startr_props_teeth:  # Prove the dead-prop gate can fail
	@python3 scripts/gates/startr-props.py --self-test

# ruff_gate — the Python linter. Nothing else in this repo reads Python
# semantics: bandit reads security, ruff format reads formatting, and the
# chat-path ratchet reads six shapes of one file. Ruff read all backend files
# in 40ms and found the one undefined name in the tree — the frozen NameError
# then at middleware.py:1209. Config and the reasoning behind every ignored
# rule live in app/pyproject.toml under [tool.ruff].
ruff_gate:  # Gate: ruff clean
	@scripts/gates/ruff/run-gate.sh check

# ruff_format_check — the format half of `lint`. The whole backend was
# reformatted on 2026-08-17 (the sequenced job: reformat, re-point the
# chat-path fences and citations, oracle byte-identical) and black retired
# with the same change; ruff format is the only formatter now.
ruff_format_check:  # Gate: ruff format clean
	@scripts/gates/ruff/run-gate.sh format-check

# ruff_format_fix — applies the formatter. If middleware.py is in the diff,
# re-point the chat-path fences and citations before committing.
ruff_format_fix:
	@scripts/gates/ruff/run-gate.sh format-fix

# cognitive_complexity — the depth ratchet for the whole backend. Cyclomatic
# complexity sat flat at F (58) across the three passes that cut
# process_chat_response by 30%; radon's maintainability index moved the WRONG
# way on a commit that changed no code at all. Cognitive complexity was the only
# measure of the five benched that registered the work: 826 to 578.
cognitive_complexity:  # Ratchet: cognitive complexity (needs a local baseline)
	@scripts/gates/cognitive-complexity/run-gate.sh

# cognitive_complexity_tighten — lower the baseline to what the tree earns today.
cognitive_complexity_tighten:
	@scripts/gates/cognitive-complexity/run-gate.sh --tighten

# cognitive_complexity_teeth — prove the ratchet still fails a worsened tree.
cognitive_complexity_teeth:
	@scripts/gates/cognitive-complexity/run-gate.sh --self-test

lint: docs_gate pipefail_lint in_container_tools ruff_gate ruff_format_check cognitive_complexity  # Lint: docs, pipefail, ruff, ruff format, eslint, svelte-check, prettier
	@echo "=== Frontend lint (eslint + svelte-check) ==="
	cd app && bun run lint:frontend
	cd app && bun run lint:types
	@echo ""
	@echo "=== Format check (prettier) ==="
	cd app && bunx prettier --check "**/*.{js,ts,svelte,css,md,html,json}"

# ===========================================================================

.PHONY: $(shell grep -hoE '^[a-zA-Z_][a-zA-Z0-9_-]*:' $(MAKEFILE_LIST) | tr -d ':')
# Derived, not hand-listed. There were 104 targets and 14 declarations, so
# 90 were one same-named file away from silently not running.


# Version Management with Git Flow
# --------------------------------
# Requires git-flow-next (Go rewrite). The old bash AVH edition is not supported.
# Install: brew install git-flow-next
#
# These commands manage semantic versioning with Git Flow workflow.
# All version tags start with 'v' (e.g., v1.2.3) following semantic versioning principles:
# - major_release: Increments the first number (e.g., v1.2.3 -> v2.0.0)
# - minor_release: Increments the second number (e.g., v1.2.3 -> v1.3.0)
# - patch_release: Increments the third number (e.g., v1.2.3 -> v1.2.4)
# - hotfix: Adds or increments a fourth number (e.g., v1.2.3 -> v1.2.3.1)
#
# The 'v' prefix is consistently preserved in all version tags and branches.

require_gitflow_next:
	@if ! git flow version 2>/dev/null | grep -q 'git-flow-next'; then \
		echo "Error: git-flow-next required (Go rewrite). Install: brew install git-flow-next"; \
		exit 1; \
	fi

# Shared "Next steps" cascade for the three release-start targets.
# Single source of truth — if the release flow changes, edit here.
define next_steps_release
	@echo ""
	@echo "=== Release branch created ==="
	@echo "Next steps:"
	@echo "  1. make bump_release_version     # Write the version into app/package.json and distribution.env"
	@echo "  2. Edit CHANGELOG.md with release notes, then commit"
	@echo "  3. make release_smoke            # Build :X.Y.Z + smoke native + amd64"
	@echo "  4. (Staging deploy + verify against :X.Y.Z image)"
	@echo "  5. make ghcr_login               # Authenticate with GHCR"
	@echo "  6. make ship                     # Finish, push image, publish catalog"
endef

# Hotfix variant — same shape, hotfix-flavored copy.
define next_steps_hotfix
	@echo ""
	@echo "=== Hotfix branch created ==="
	@echo "Next steps:"
	@echo "  1. Fix the issue, then commit"
	@echo "  2. make bump_release_version     # Write the version into app/package.json and distribution.env (+ commit)"
	@echo "  3. make release_smoke            # Build :X.Y.Z + smoke native + amd64"
	@echo "  4. (Staging deploy + verify)"
	@echo "  5. make ghcr_login"
	@echo "  6. make ship                     # Same door as a release; finish_flow knows"
endef

minor_release: require_gitflow_next  # Start a git-flow release branch, minor bump
	@# Start a minor release with incremented minor version
	git flow release start $$(git tag -l 'v[0-9]*' --sort=-v:refname | sed 's/^v//' | head -n 1 | awk -F'.' '{print $$1"."$$2+1".0"}')
	$(next_steps_release)

patch_release: require_gitflow_next  # Start a git-flow release branch, patch bump
	@# Start a patch release with incremented patch version
	git flow release start $$(git tag -l 'v[0-9]*' --sort=-v:refname | sed 's/^v//' | head -n 1 | awk -F'.' '{print $$1"."$$2"."$$3+1}')
	$(next_steps_release)

major_release: require_gitflow_next  # Start a git-flow release branch, major bump
	@# Start a major release with incremented major version
	git flow release start $$(git tag -l 'v[0-9]*' --sort=-v:refname | sed 's/^v//' | head -n 1 | awk -F'.' '{print $$1+1".0.0"}')
	$(next_steps_release)

hotfix: require_gitflow_next  # Start a git-flow hotfix branch
	@# Start a hotfix with incremented patch.patch version (fourth component)
	git flow hotfix start $$(git tag -l 'v[0-9]*' --sort=-v:refname | sed 's/^v//' | head -n 1 | awk -F'.' '{if (NF < 4) print $$1"."$$2"."$$3".1"; else print $$1"."$$2"."$$3"."$$4+1}')
	$(next_steps_hotfix)

# Finish a release or hotfix with plain git — NOT git-flow-next's finish.
#
# git-flow-next's finish repeatedly stranded releases: it committed a
# fast-forward as an empty merge, misread skipped pre-commit hooks as a
# failure, and (3.0.0) ran a remote-branch sync check that dies when the
# topic branch was never pushed — leaving a half-done finish plus a stale
# state file. We drove the merges by hand to recover every time, so that is
# the default now. git flow release/hotfix START still creates branches.
#
# The version comes from the in-progress release/*|hotfix/* branch, which is
# authoritative; RELEASE_VERSION (a make var that falls back to the latest tag
# off-branch) is only the fallback for the re-push case after the branch is
# gone. Every step is idempotent — a merge already in master or develop is
# skipped, an existing tag is skipped — so a conflict-and-retry RESUMES rather
# than double-merging or wedging. No git-flow state file exists, so no
# self-heal target is needed. The topic branch is never pushed; results push
# explicitly at the end. distribution_verify still guards the hardlink chain.
define finish_flow
	@set -e; \
	br="$$(git for-each-ref --format='%(refname:short)' refs/heads/release refs/heads/hotfix 2>/dev/null | head -1)"; \
	if [ -n "$$br" ]; then ver="$${br#*/}"; else ver="$(RELEASE_VERSION)"; fi; \
	test -n "$$ver" || { echo "Nothing to finish: no release/*|hotfix/* branch and no version (already complete?)."; exit 0; }; \
	tag="v$$ver"; \
	master="$$(git config --get gitflow.branch.master 2>/dev/null || echo master)"; \
	develop="$$(git config --get gitflow.branch.develop 2>/dev/null || echo develop)"; \
	if [ -n "$$(git status --porcelain --untracked-files=no)" ]; then \
		echo "ERROR: working tree has uncommitted tracked changes — commit or stash first."; \
		git status --short; exit 1; \
	fi; \
	echo "=== Finishing $$ver (plain git; no git-flow finish) ==="; \
	if [ -n "$$br" ]; then echo "  $$br -> $$master + $$develop, tag $$tag"; \
	else echo "  branch already merged/gone — resuming push (tag $$tag)"; fi; \
	if [ -n "$$br" ]; then \
		git checkout "$$master"; \
		if git merge-base --is-ancestor "$$br" HEAD; then echo "  $$master already contains $$br — skip merge"; \
		else git merge --no-ff --no-verify -m "Merge branch '$$br'" "$$br"; fi; \
	fi; \
	if git rev-parse -q --verify "refs/tags/$$tag" >/dev/null; then echo "  tag $$tag exists — skip"; \
	else git tag -a "$$tag" -m "Release $$tag"; fi; \
	if [ -n "$$br" ]; then \
		git checkout "$$develop"; \
		if git merge-base --is-ancestor "$$br" HEAD; then echo "  $$develop already contains $$br — skip merge"; \
		else git merge --no-ff --no-verify -m "Merge branch '$$br'" "$$br"; fi; \
		git branch -d "$$br"; \
	fi; \
	git checkout "$$develop"; \
	git push origin "$$develop"; \
	git push origin "$$master"; \
	git push --tags; \
	echo ""; \
	echo "=== $$ver complete — pushed $$develop + $$master + tag $$tag ==="
endef

# Minimum Docker memory for the multi-arch build, in GiB. 2.3.0 died with buildx
# OOM mid-push, leaving a tag on origin and no image behind it. Override on the
# command line if your host genuinely needs less.
RELEASE_MIN_DOCKER_GIB ?= 8
# Free space on the HOST volume holding the runtime's disk (Colima's, OrbStack's or
# Docker Desktop's, whichever docker's context uses). 3.2.0 filled it mid-build.
RELEASE_MIN_BUILD_DISK_GIB ?= 30

# release_preflight — the four things that can only be checked against the
# outside world. Everything else this used to hold has been designed away.
#
# It deliberately does NOT compare SERVER_TAG to the version being released.
# Those are different facts (see the IMAGE_TAG comment at the top of this file),
# and an earlier draft of this target got that wrong.
#
# Runs BEFORE release_smoke, not after: a preflight that fires at the end of a
# twenty-minute build has already wasted the twenty minutes.
release_preflight:  # Release gate: gh auth, docker memory, host disk, local registry, tag not published, CHANGELOG entry
	@set -e; \
	ver="$(RELEASE_VERSION)"; \
	if [ -z "$$ver" ]; then \
		echo "release_preflight: RELEASE_VERSION is empty. Are you on a release/ or hotfix/ branch?"; exit 1; \
	fi; \
	echo "=== release_preflight for $$ver ==="; \
	if ! gh auth status >/dev/null 2>&1; then \
		echo "  FAIL  gh CLI is not authenticated. The push would fail after the tag is cut."; \
		echo "        Fix: gh auth login"; exit 1; \
	fi; \
	echo "  ok    gh authenticated"; \
	mem=$$(docker info --format '{{.MemTotal}}' 2>/dev/null) || mem=0; \
	need=$$(( $(RELEASE_MIN_DOCKER_GIB) * 1024 * 1024 * 1024 )); \
	if [ "$$mem" = "0" ]; then \
		echo "  FAIL  docker daemon is not reachable."; exit 1; \
	elif [ "$$mem" -lt "$$need" ]; then \
		echo "  FAIL  docker has $$(( mem / 1024 / 1024 / 1024 ))GiB, and the multi-arch build wants $(RELEASE_MIN_DOCKER_GIB)GiB."; \
		echo "        2.3.0 OOMed here, after the tag was already on origin."; \
		echo "        Fix: raise the VM memory, or override RELEASE_MIN_DOCKER_GIB=<n>."; exit 1; \
	fi; \
	echo "  ok    docker up with $$(( mem / 1024 / 1024 / 1024 ))GiB"; \
	python3 scripts/gates/docker-disk-free.py $(RELEASE_MIN_BUILD_DISK_GIB); \
	scripts/gates/docker-preflight.sh registry $(CONTAINER_RUNTIME); \
	echo "  ok    sprig_publish will use this context's local-registry"; \
	if [ -n "$$(git ls-remote --tags origin "refs/tags/v$$ver" 2>/dev/null)" ]; then \
		echo "  FAIL  tag v$$ver is already on origin. This release has been cut before."; \
		echo "        Both 2.3.0 and 3.1.0 reached this state and were recovered by hand."; \
		echo "        Fix: publish the existing tag's image, or release a new version."; exit 1; \
	fi; \
	echo "  ok    v$$ver is not yet on origin"; \
	if ! grep -qE "^## \[$$ver\]" CHANGELOG.md; then \
		echo "  FAIL  CHANGELOG.md has no '## [$$ver]' section."; \
		echo "        Nothing can derive this one: it is prose, and it has to be written."; exit 1; \
	fi; \
	echo "  ok    CHANGELOG.md has a [$$ver] section"; \
	echo "=== release_preflight passed ==="

release_finish: distribution_verify  # Merge the release branch to master + develop, tag, push
	$(finish_flow)

# finish_flow discovers release/ vs hotfix/ from the branch itself, so these two
# recipes were byte-identical. One body now, and the name survives because it is
# an affordance: a hotfix operator who types a target that does not exist reaches
# for `git` by hand, and hand-typed git is what cut this repo's only lightweight tag.
hotfix_finish: release_finish  # Same as release_finish; finish_flow self-discovers

# PRIVATE (leading underscore, no # comment, so `make help` cannot list it).
#
# This is the irreversible half of a release: it pushes a multi-arch image to a
# public registry under a tag that other people will pull. There were three doors
# into it and the documented one skipped sprig_publish, which is how a new Sprig
# shipped internal-only and unpullable. The fix is not another check placed
# nearby — it is that the door is no longer reachable by accident. `ship` is the
# way in, for releases and hotfixes alike, because release_smoke accepts both
# branch shapes and finish_flow works out which it is on.
_release_and_push_GHCR: release_preflight release_smoke release_finish
	@echo ""
	@echo "=== Building and pushing to GHCR ==="
	@$(MAKE) _it_build_multi_arch_push_GHCR
	@echo ""
	@echo "=== Verifying the pushed manifest is present + multi-arch ==="
	@$(MAKE) verify_ghcr_manifest
	@echo ""
	@echo "=== Pinning SERVER_TAG=$(IMAGE_TAG) in distribution.env ==="
	@$(MAKE) _pin_server_tag IMAGE_TAG=$(IMAGE_TAG)
	@echo ""
	@echo "=== $(IMAGE_TAG) published ==="
	@echo "Verify: docker pull $(GHCR_IMAGE_NAME):$(IMAGE_TAG)"
	@echo "Verify: docker pull $(GHCR_IMAGE_NAME):latest"
	@echo "Next:   make deploy   (try.sage.is first, then sage.startr.cloud)"

# deploy reads the admin key from the vault through sage-secret, so .env's
# plaintext copy no longer reaches the rollout (2026-11-03); deploy.py writes
# the database backup to Somma 02 encrypted, never as a plaintext file.
deploy:  ## Put SERVER_TAG (or TAG=) live: try.sage.is, then sage.startr.cloud after a DB backup (APPS= to pick)
	@SAGE_STARTR_CLOUD_ADMIN_KEY=bw:sage-startr-cloud-admin-key sage-secret run -- \
		python3 scripts/deploy.py --image $(IMAGE) --tag $(or $(TAG),$(SERVER_TAG)) $(APPS)

# deploy_tests — the deploy backup lands encrypted and decrypt-verified (host, seconds).
deploy_tests:  # Gate: deploy.py's encrypted backup, with a stand-in sage-secret
	@cd scripts && python3 -B -m unittest -q test_deploy

deploy_rollback:  ## Run APP= on the version before the current one again
	@test -n "$(APP)" || { echo "usage: make deploy_rollback APP=<CapRover app, see deploy/instances.toml>"; exit 1; }
	@cr-deploy rollback $(APP)

things_clean:
	git clean --exclude=!.env -Xdf


it_start:
	$(CONTAINER_RUNTIME) start $(CONTAINER_NAME)

it_start_and_build: it_build
	$(CONTAINER_RUNTIME) start $(CONTAINER_NAME)

it_update:
	@echo "Pulling latest changes and rebuilding container..."
	@git pull
	$(CONTAINER_RUNTIME) stop $(CONTAINER_NAME) || true
	@make it_build
	@make it_run

# ---------------------------------------------------------------------------
# try.sage trial mode (workshop / demo deployment)
# ---------------------------------------------------------------------------
# Boots the same image as `it_run` but flips on the trial runtime: hidden LLM
# connection, persona seeds, 24h auto-reset, banner. The hidden connection
# secrets stay env-only — the API key never lands in the config DB. See
# docs/try-sage-deployment.md.
TRY_SAGE_USER_SEAT_COUNT      ?= 3
TRY_SAGE_RESET_INTERVAL_HOURS ?= 24

# Dedicated volume for trial state. Stays separate from VOLUME_DATA so a
# workstation can run a production container and a trial container at the
# same time without cross-contamination. Override at the command line if
# you want to share the prod volume on purpose.
TRY_SAGE_VOLUME_DATA          ?= sage-try-data:/app/backend/data

# Trial run: COMMON + dedicated trial volume. No WEBUI_SECRET_KEY
# pass-through — try.sage rotates session keys per reset.
TRY_SAGE_DOCKER_RUN_ARGS := $(COMMON_RUN_ARGS) \
	-v $(TRY_SAGE_VOLUME_DATA)

try_sage_start:
	@# Fail fast on missing secrets so the operator sees the problem before
	@# the container boots into a half-configured trial. TRY_SAGE_LLM_MODELS
	@# is intentionally NOT in this list — empty means "expose the upstream
	@# provider's full model list". Operators opt in to narrowing.
	@for v in TRY_SAGE_LLM_API_URL TRY_SAGE_LLM_API_KEY; do \
		eval "val=\$$$$v"; \
		if [ -z "$$val" ]; then \
			echo "Error: $$v is not set. Put it in .env or export it before running this target."; \
			echo "       See docs/try-sage-deployment.md for the full env contract."; \
			exit 1; \
		fi; \
	done
	@echo "Starting try.sage trial container ($(CONTAINER_NAME)) in foreground. Ctrl-C to stop."
	@# WEBUI_URL drives the host portion of every persona magic-link URL
	@# the seed prints to the terminal. Forward it explicitly so what the
	@# operator sees in their shell wins over whatever's in .env. If it's
	@# unset in the shell environment the backend falls back to
	@# `http://localhost:8080` (matches PORT_MAPPING above).
	$(VAULT) $(CONTAINER_RUNTIME) run $(TRY_SAGE_DOCKER_RUN_ARGS) \
		-e ENABLE_TRY_SAGE=true \
		$(if $(WEBUI_URL),-e WEBUI_URL="$(WEBUI_URL)",) \
		-e TRY_SAGE_LLM_API_URL \
		-e TRY_SAGE_LLM_API_KEY \
		-e TRY_SAGE_LLM_MODELS="$(TRY_SAGE_LLM_MODELS)" \
		-e TRY_SAGE_USER_SEAT_COUNT="$(TRY_SAGE_USER_SEAT_COUNT)" \
		-e TRY_SAGE_RESET_INTERVAL_HOURS="$(TRY_SAGE_RESET_INTERVAL_HOURS)" \
		$(IMAGE_NAME):$(IMAGE_TAG)

# Rebuild image and restart. The dev loop's "I edited code, now show me"
# target. We drop any stale trial container first so `docker run --name`
# doesn't conflict (e.g. if the operator backgrounded a previous run with
# ctrl-z + bg). Foreground at the end so logs stream to the terminal.
try_sage_reset:
	@$(CONTAINER_RUNTIME) rm -f $(CONTAINER_NAME) 2>/dev/null || true
	$(MAKE) it_build
	$(MAKE) try_sage_start

# Print the persona magic-link URLs for the running trial container.
# Reads `/api/v1/sage/runtime/personas` and pretty-prints. Useful when
# you've forgotten which links are live and don't want to scroll back
# through container logs.
try_sage_links:
	@echo "Trial welcome URL: http://localhost:$(LOCAL_PORT)/auth (open in incognito)"
	@echo ""
	@curl -fsS http://localhost:$(LOCAL_PORT)/api/v1/sage/runtime/personas 2>/dev/null \
		| python3 -c "import json, sys;\
[print(f\"  {p['key']:12}  {p['login_url']}\") for p in json.load(sys.stdin)]" \
		|| echo "  (container not responding on :$(LOCAL_PORT) — is it running?)"
# ---------------------------------------------------------------------------
# Distribution.env sibling copies (Jidoka 自働化 primitive)
# ---------------------------------------------------------------------------
# distribution.env carries the canonical distribution facts (image, server tag,
# volume, install command, CLI version) shared by this repo, homebrew-apps and
# WEB-Sage.Education-docs. Each repo holds an ORDINARY COPY.
#
# It used to be one inode with three names. That propagated an edit instantly,
# which was the appeal, but a hardlink has no owner, so a break could not be
# settled by asking who was right — hence a NEWEST-WINS version ladder, a healer
# on three git stages and a link-count derivation. Roughly 155 lines answering a
# question that existed only because the link broke. And it broke SILENTLY: `cp`
# or macOS `sed -i` replaces the inode, leaving byte-identical files and nothing
# to stage. Measured 2026-08-12: three links to one, sha unchanged.
#
# No repo is declared the owner, because two of them legitimately write different
# fields — homebrew-apps owns CLI_VERSION, this repo owns SERVER_TAG. A declared
# owner would silently clobber the other. So divergence is REPORTED, not
# arbitrated, which is what a two-writer file actually needs. `distribution_sync`
# publishes this repo's copy; running it is the deliberate act of saying "mine is
# the one". `release_finish` calls `distribution_verify`, so a release halts on a
# divergence rather than picking a winner.
#
# `cmp` is true whether the files are one inode or three copies, so this change
# has no flag day: an existing hardlinked chain passes unchanged.

# Where the sibling repos live. Override if they are checked out elsewhere.
SIBLING_HOMEBREW ?= ../homebrew-apps
SIBLING_DOCS     ?= ../WEB-Sage.Education-docs
DIST_PEERS        = $(SIBLING_HOMEBREW)/distribution.env $(SIBLING_DOCS)/distribution.env

# Both targets report the COUNT. A gate that compares nothing must not print the
# same word as a gate that compared everything — that is how parity_gate reported
# success forever while watching nothing. "0 compared" reads as skipped.
distribution_verify:  ## Assert every sibling copy of distribution.env matches this one
	@test -f distribution.env || { echo "FAIL: no distribution.env in this repo."; exit 1; }
	@n=0; for p in $(DIST_PEERS); do [ -f "$$p" ] || continue; n=$$((n+1)); \
		cmp -s distribution.env "$$p" || { echo "FAIL: $$p differs. Reconcile by hand, then 'make distribution_sync'."; exit 1; }; \
	done; echo "OK: distribution.env matches $$n sibling(s) present."

distribution_sync:  ## Publish this repo's distribution.env to the sibling repos
	@for p in $(DIST_PEERS); do d=$$(dirname "$$p"); \
		if [ ! -d "$$d" ]; then echo "  skipped (absent): $$p"; \
		elif cmp -s distribution.env "$$p"; then echo "  already equal:    $$p"; \
		else cp distribution.env "$$p.new" && mv "$$p.new" "$$p" && echo "  published:        $$p"; fi; \
	done
	@$(MAKE) -s distribution_verify


# Rewrites SERVER_TAG in this repo's distribution.env, then publishes it. The old
# version wrote through a temp file to preserve the inode, because a rename would
# have severed the hardlink; there is no hardlink to sever now, so it writes in
# place. Verify runs BEFORE the edit on purpose: if a sibling has diverged, the
# release stops before anything is rewritten, rather than after sync has already
# overwritten whatever that sibling was holding.
_pin_server_tag:
	@test -n "$(IMAGE_TAG)" || { echo "ERROR: _pin_server_tag needs IMAGE_TAG=X.Y.Z"; exit 1; }
	@$(MAKE) -s distribution_verify
	@perl -i -pe 's/^SERVER_TAG=.*/SERVER_TAG=$(IMAGE_TAG)/' distribution.env
	@# Assert the RESULT, not the attempt. `perl -i` matching nothing changes
	@# nothing and exits 0, so without this the next line reports a pin that never
	@# happened — the same silent-no-op that the README version writer produced.
	@grep -qx "SERVER_TAG=$(IMAGE_TAG)" distribution.env || { \
		echo "FAIL: SERVER_TAG=$(IMAGE_TAG) not present after the rewrite."; exit 1; }
	@$(MAKE) -s distribution_sync
	@echo "OK: distribution.env SERVER_TAG=$(IMAGE_TAG)"

## >>> startr worktree block v1 (startr.sh/Makefile, 2026-11-12) >>>
## One checkout per repo. A worktree is for one parallel task, and it goes
## the day its branch lands; a landed branch goes too. wt_check fails while
## either lingers, so the rule is a gate, not a memory.
## To update a repo, replace everything between the two marker lines.
## Guide: https://startr.sh/docs/makefile-worktrees/
##   make wt NAME=quick-note       feature/quick-note from WT_BASE, in ../<repo>-wt/quick-note
##   make wt NAME=fix/typo         a name with a slash is the branch; the folder is fix-typo
##   make wt_list                  each worktree and spare branch: ahead/behind, changes, age
##   make wt_done NAME=quick-note  clean and landed only: removes the worktree and its branch
##   make wt_tidy                  wt_done for every clean, landed worktree and branch
##   make wt_check                 fails on a landed worktree or branch, or one over WT_DAYS
## "Landed" means merging the branch into WT_BASE changes nothing: merged,
## squashed or rebased in. The remote branch is never touched.
WT_BASE ?= $(shell for b in develop main master; do git rev-parse -q --verify "refs/heads/$$b" >/dev/null && { echo $$b; break; }; done)
WT_MAX ?= 3
WT_DAYS ?= 3
WT_KEEP ?= develop main master gh-pages

.PHONY: wt wt_list wt_done wt_tidy wt_check

## Shell functions the five targets share. Every worktree but the main
## checkout prints as "path<TAB>branch" ("-" when detached).
define wt_sh
tab=$$(printf '\t'); now=$$(date +%s); base="$(WT_BASE)"; \
main=$$(cd "$$(git rev-parse --path-format=absolute --git-common-dir)/.." && pwd); \
root="$$main-wt"; \
git worktree prune; \
worktrees() { git worktree list --porcelain | awk '/^worktree /{n++; p=substr($$0,10)} n>1 && /^branch /{print p "\t" substr($$0,19)} n>1 && /^detached/{print p "\t-"}'; }; \
spare_branches() { held=$$(git worktree list --porcelain | sed -n 's|^branch refs/heads/||p'); \
	git for-each-ref --format='%(refname:short)' refs/heads | while read -r b; do \
	case " $(WT_KEEP) $$base " in *" $$b "*) continue;; esac; \
	printf '%s\n' "$$held" | grep -qxF "$$b" || echo "$$b"; done; }; \
contained() { git merge-base --is-ancestor "$$1" "$$base" && return 0; \
	t=$$(git merge-tree --write-tree "$$base" "$$1" 2>/dev/null) && [ "$$t" = "$$(git rev-parse "$$base^{tree}")" ]; }; \
worked() { [ "$$(git reflog show "refs/heads/$$1" 2>/dev/null | wc -l | tr -d ' ')" -gt 1 ]; }; \
age() { c=$$(git reflog show --date=unix --format=%gd "refs/heads/$$1" 2>/dev/null | tail -1 | sed -n 's/.*@{\([0-9]*\)}$$/\1/p'); \
	[ -n "$$c" ] && echo $$(( (now - c) / 86400 )) || echo 0; }; \
changes() { git -C "$$1" status --porcelain | wc -l | tr -d ' '; }; \
remove_one() { if [ -n "$$1" ]; then git worktree remove "$$1" || return 1; echo "Removed $$1"; fi; \
	if [ "$$2" != "-" ]; then git branch -D "$$2" >/dev/null && echo "Deleted $$2 (its work is in $$base)"; \
	git rev-parse -q --verify "refs/remotes/origin/$$2" >/dev/null && echo "  origin still has it: git push origin --delete $$2"; fi; \
	rmdir "$$root" 2>/dev/null; true; }
endef

## The bodies of wt_list and wt_check, shared with wt and wt_tidy. They are
## defines, not recursive $(MAKE) calls, so `make -n wt` runs nothing.
define wt_list_sh
echo "base: $${base:-none}"; \
worktrees | while IFS="$$tab" read -r p b; do \
	n=$$(changes "$$p"); line="$$p  $$b  $$n changed"; \
	if [ "$$b" != "-" ] && [ -n "$$base" ]; then \
		line="$$line  +$$(git rev-list --count "$$base..$$b")/-$$(git rev-list --count "$$b..$$base")  $$(age "$$b")d"; \
		[ "$$n" = 0 ] && worked "$$b" && contained "$$b" && line="$$line  LANDED: make wt_done"; \
	fi; echo "$$line"; done; \
[ -n "$$base" ] && spare_branches | while read -r b; do \
	line="branch $$b  +$$(git rev-list --count "$$base..$$b")/-$$(git rev-list --count "$$b..$$base")  $$(age "$$b")d"; \
	contained "$$b" && line="$$line  LANDED: make wt_done NAME=$$b"; echo "$$line"; done; true
endef

define wt_check_sh
[ -n "$$base" ] || { echo "wt_check: no develop, main or master branch here; skipped"; exit 0; }; \
bad=$$( worktrees | while IFS="$$tab" read -r p b; do \
	[ "$$b" = "-" ] && continue; \
	[ "$$(changes "$$p")" = 0 ] && worked "$$b" && contained "$$b" && { echo "  landed worktree: $$p ($$b)"; continue; }; \
	[ "$$(age "$$b")" -le $(WT_DAYS) ] || echo "  $$(age "$$b") days old: $$p ($$b); land it or make wt_done"; done; \
	spare_branches | while read -r b; do contained "$$b" && echo "  landed branch: $$b"; done ); \
[ -z "$$bad" ] || { echo "wt_check failed (WT_DAYS=$(WT_DAYS)):"; echo "$$bad"; echo "make wt_tidy clears what landed; land or drop the rest."; exit 1; }
endef

wt:
	@[ "$(origin NAME)" = "command line" ] || { echo "Usage: make wt NAME=quick-note"; exit 1; }; \
	$(wt_sh); [ -n "$$base" ] || { echo "No develop, main or master branch: set WT_BASE"; exit 1; }; \
	case "$(NAME)" in */*) b="$(NAME)";; *) b="feature/$(NAME)";; esac; \
	dir="$$root/$$(echo "$(NAME)" | tr / -)"; \
	open=$$(worktrees | wc -l | tr -d ' '); \
	[ "$$open" -lt $(WT_MAX) ] || { echo "$$open worktrees open, and WT_MAX is $(WT_MAX). Land one, then make wt_done."; worktrees; exit 1; }; \
	( $(wt_check_sh) ) || { echo "Clear those before a new worktree."; exit 1; }; \
	! git rev-parse -q --verify "refs/heads/$$b" >/dev/null || { echo "$$b already exists"; exit 1; }; \
	git worktree add -q -b "$$b" "$$dir" "$$base" && \
	echo "Ready: cd $$dir ($$b from $$base). When it lands: make wt_done NAME=$(NAME)"

wt_list:
	@$(wt_sh); $(wt_list_sh)

wt_done:
	@[ "$(origin NAME)" = "command line" ] || { echo "Usage: make wt_done NAME=quick-note"; exit 1; }; \
	$(wt_sh); [ -n "$$base" ] || { echo "No develop, main or master branch: set WT_BASE"; exit 1; }; \
	case "$(NAME)" in */*) want="$(NAME)";; *) want="feature/$(NAME)";; esac; \
	dir="$$root/$$(echo "$(NAME)" | tr / -)"; \
	hit=$$(worktrees | awk -F"$$tab" -v d="$$dir" -v b="$$want" '$$1==d || $$2==b {print; exit}'); \
	if [ -n "$$hit" ]; then p=$${hit%%"$$tab"*}; b=$${hit#*"$$tab"}; \
	elif git rev-parse -q --verify "refs/heads/$$want" >/dev/null; then p=; b="$$want"; \
	else echo "No worktree at $$dir and no branch $$want"; exit 1; fi; \
	if [ -n "$$p" ]; then \
		case "$$(pwd -P)/" in "$$(cd "$$p" && pwd -P)/"*) echo "Run it from $$main, not from inside the worktree"; exit 1;; esac; \
		n=$$(changes "$$p"); [ "$$n" = 0 ] || { echo "$$p has $$n uncommitted changes:"; git -C "$$p" status --short; exit 1; }; \
	fi; \
	[ "$$b" = "-" ] || contained "$$b" || { echo "$$b is not in $$base yet: $$(git rev-list --count "$$base..$$b") commits to land"; exit 1; }; \
	remove_one "$$p" "$$b"

wt_tidy:
	@$(wt_sh); [ -n "$$base" ] || { echo "No develop, main or master branch: set WT_BASE"; exit 1; }; \
	worktrees | while IFS="$$tab" read -r p b; do \
		[ "$$b" != "-" ] && [ "$$(changes "$$p")" = 0 ] && worked "$$b" && contained "$$b" && remove_one "$$p" "$$b"; done; \
	spare_branches | while read -r b; do contained "$$b" && remove_one "" "$$b"; done; \
	$(wt_list_sh)

wt_check:
	@$(wt_sh); $(wt_check_sh)
## <<< startr worktree block v1 <<<
