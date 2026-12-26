# Makefile for kube-coder
.PHONY: keeper-build-local build push deploy-base deploy-all clean help status version deploy logs shell test rollback delete-user migrate-user migrate-all migrate-status backup-user restore-user new-user validate-user doctor require-user release users-sync dashboard-web dashboard-web-install dashboard-web-test dashboard-web-clean python-tests python-coverage dashboard-web-coverage coverage test-coverage local local-up local-build local-secret local-deploy local-forward local-info local-down mobile-install mobile-typecheck mobile-web mobile-export-web mobile-screenshots mobile-android-screenshots mobile-ensure-ios-version mobile-build mobile-build-ios mobile-build-android mobile-submit-ios mobile-submit-android mobile-fastlane-install mobile-metadata mobile-metadata-text mobile-ios-screenshots mobile-ios-listing mobile-metadata-download mobile-play-metadata mobile-play-metadata-text mobile-play-metadata-download mobile-clean keeper-test

# =============================================================================
# Generic per-user helpers
# =============================================================================
# Resolve a user's values directory in this order:
#   1. deployments/<user>/         (public, committed)
#   2. users-private/<user>/       (gitignored, private)
# Same lookup applies to its secrets dir. All *.yaml files in the secrets
# dir (claude.yaml, github-app.yaml, oauth2.yaml, …) are auto-included.
#
# Usage:
#   make deploy   USER=chase
#   make logs     USER=chase
#   make shell    USER=chase
#   make test     USER=chase
#   make rollback USER=chase

# Resolve a user's config across roots, first match wins: legacy ./deployments,
# this repo's ./users-private, then ./.users (a checkout of the GitOps repo via
# `make users-sync`). The GitOps checkout is the unifying store — once a user is
# migrated there and removed from ./users-private, the same `make` targets keep
# working against the synced copy.
user_dir = $(firstword $(wildcard ./deployments/$(1) ./users-private/$(1) ./.users/users-private/$(1)))
values_file = $(call user_dir,$(1))/values.yaml
secrets_dir = $(firstword $(wildcard ./secrets/$(1) ./users-private/$(1)/secrets ./.users/users-private/$(1)/secrets))
# Build a `-f path` arg for every *.yaml inside the resolved secrets dir.
secret_flags = $(foreach f,$(wildcard $(call secrets_dir,$(1))/*.yaml),-f $(f))

# Resolve the image ref (repository:tag) a user's pod currently pins, read
# straight from their values.yaml `image:` block. Empty when a workspace pins
# no image.tag. Helper only — `make ship` no longer builds this tag; it repins
# the user to the release tag devlaptop-$(VERSION) and deploys (see `ship`).
user_image = $(shell awk '/^image:/{i=1;next} i&&/^[^[:space:]]/{exit} i&&/^[[:space:]]*repository:[[:space:]]*/{r=$$2} i&&/^[[:space:]]*tag:[[:space:]]*/{t=$$2} END{if(r&&t)print r":"t}' $(call values_file,$(1)))

# Namespace a user's workspace lives in. Single source of truth is the
# `namespace:` field in their values.yaml (set to ws-<user> by the scaffold and
# the controller); falls back to the ws-<user> convention when the file is
# absent (e.g. orphan cleanup). This is what lets each tenant own an isolated
# namespace (#103) while the same targets keep working. The control-plane
# NAMESPACE below stays for cluster-shared releases (base infra, controller).
ws_namespace = $(shell ns=$$(awk '/^namespace:/{print $$2; exit}' $(call values_file,$(1)) 2>/dev/null); echo "$${ns:-ws-$(1)}")

# Variables
REGISTRY := registry.digitalocean.com/resourceloop/coder
IMAGE_NAME := devlaptop
# The release version. Tags the image `make build` / `make push` / `make release`
# produce ($(IMAGE) below), and the tag `make ship USER=<x>` repins a user onto.
# Bumped automatically by scripts/release.sh.
VERSION := v1.108.0
PLATFORM := linux/amd64
# Control-plane namespace: the shared base-infrastructure + workspace-controller
# releases live here. Per-#103 individual workspaces live in their OWN ws-<user>
# namespace (see ws_namespace above), NOT here.
NAMESPACE := coder
# Namespace the shared regcred image-pull Secret is copied FROM when standing up
# a new per-workspace namespace (#103). Override if your registry secret lives
# elsewhere.
REGCRED_SRC_NAMESPACE ?= $(NAMESPACE)

# Docker image full name
IMAGE := $(REGISTRY):$(IMAGE_NAME)-$(VERSION)
# The lean `core` target of the same Dockerfile (#1038): dashboard, terminal
# and agents, without the SDKs, code-server, T3 or the browser desktop.
IMAGE_CORE := $(REGISTRY):$(IMAGE_NAME)-core-$(VERSION)

# Default target
.DEFAULT_GOAL := help

help: ## Show this help message
	@echo "Usage: make [target]"
	@echo ""
	@echo "Targets:"
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {printf "  %-20s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# =============================================================================
# Docker Image
# =============================================================================

build: ## Build Docker image for amd64 architecture (loads into local Docker)
	@echo "Building $(IMAGE) for $(PLATFORM)..."
	docker buildx build \
		--platform $(PLATFORM) \
		-t $(IMAGE) \
		-f devlaptop/Dockerfile \
		--load \
		.

build-core: ## Build the lean `core` image target (#1038) for amd64 (loads into local Docker)
	@echo "Building $(IMAGE_CORE) (--target core) for $(PLATFORM)..."
	docker buildx build \
		--platform $(PLATFORM) \
		--target core \
		-t $(IMAGE_CORE) \
		-f devlaptop/Dockerfile \
		--load \
		.

# `push` is *standalone* — it builds + pushes in a single buildx invocation.
# We don't depend on `build` because that target hangs forever without an
# output flag (no --load / --push). Buildkit's layer cache makes this a no-op
# if `build` was just run.
push: ## Build and push Docker image (single buildx invocation; cache shared with `build`)
	@echo "Building + pushing $(IMAGE)..."
	# scripts/buildx-push.sh wraps the raw `docker buildx build --push`
	# call so the recurring post-push CLI hang can't block `make ship`.
	# The wrapper watches buildx output for `pushing manifest … done`
	# (the registry-confirmed success line), gives buildx 10s grace,
	# then SIGTERMs the CLI if still alive. --provenance=false +
	# --sbom=false + BUILDX_NO_DEFAULT_ATTESTATIONS=1 reduce the hang
	# frequency but don't eliminate it on Docker Desktop + the
	# docker-container driver, so the safety-kill is what actually
	# makes `make ship` deterministic. See the script header for the
	# full diagnosis.
	./scripts/buildx-push.sh "$(IMAGE)" devlaptop/Dockerfile "$(PLATFORM)"

clean: ## Clean up local Docker images
	@echo "Cleaning up local images..."
	docker rmi $(IMAGE) || true

# =============================================================================
# Deployment
# =============================================================================

# Operator preflight — the FIRST step of an Option B (cloud / multi-tenant)
# install, run BEFORE any user or workspace exists. READ-ONLY: it checks the
# documented cloud prerequisites (kubectl/helm versions, nginx-ingress, cert-
# manager + a ClusterIssuer, wildcard DNS, regcred, the GitOps repo), reports
# EVERY failure at once with a remediation, and exits non-zero if any FAILed.
# Supply DOMAIN to enable the wildcard-DNS check; NAMESPACE targets the control-
# plane namespace where regcred lives (default $(NAMESPACE)).
#   make doctor
#   DOMAIN=dev.example.io make doctor
#   NAMESPACE=coder DOMAIN=dev.example.io make doctor
doctor: ## Operator preflight for Option B — check cloud prerequisites, read-only (DOMAIN=<domain> to check wildcard DNS)
	@NAMESPACE=$(NAMESPACE) DOMAIN=$(DOMAIN) USERS_REPO=$(USERS_REPO) ./scripts/doctor.sh

deploy-base: ## Deploy base infrastructure
	@echo "Deploying base infrastructure..."
	helm upgrade base-infrastructure ./charts/base-infrastructure \
		--namespace $(NAMESPACE) \
		--install \
		--wait

# Per-user workspaces use the generic targets (USER=<name>):
#   make deploy/logs/shell/test/rollback USER=<name>
# Tracked example values live in deployments/example-user/ (oauth2) and
# deployments/example-basic-auth/ (basic auth). Real configs belong under
# users-private/<name>/ (gitignored) — scaffold with `make new-user USER=<name>`.
deploy-all: deploy-base ## Deploy base infrastructure (per-user: make deploy USER=<name>)

# =============================================================================
# Monitoring
# =============================================================================

status: ## Check deployment status
	@echo "=== Helm Releases (control-plane: $(NAMESPACE)) ==="
	@helm list -n $(NAMESPACE)
	@echo ""
	@echo "=== Workspace namespaces (#103) ==="
	@kubectl get ns -l kube-coder.dev/managed=true 2>/dev/null || echo "(none labelled kube-coder.dev/managed)"
	@echo ""
	@echo "=== Workspace pods (all per-user namespaces) ==="
	@kubectl get pods -A 2>/dev/null | awk 'NR==1 || $$1 ~ /^ws-/'
	@echo ""
	@echo "=== Workspace ingresses ==="
	@kubectl get ingress -A --no-headers 2>/dev/null | awk '$$1 ~ /^ws-/ {print $$1, $$2, $$4}'

version: ## Show current versions and config
	@echo "Current configuration:"
	@echo "  Registry:  $(REGISTRY)"
	@echo "  Image:     $(IMAGE_NAME)"
	@echo "  Version:   $(VERSION)"
	@echo "  Platform:  $(PLATFORM)"
	@echo "  Namespace: $(NAMESPACE)"
	@echo "  Full tag:  $(IMAGE)"

# Per-user logs / test / shell are the generic targets:
#   make logs USER=<name>   make test USER=<name>   make shell USER=<name>

# =============================================================================
# Generic per-user targets (USER=<name>)
# =============================================================================

# Internal: fail fast with a helpful message if USER isn't set.
require-user:
	@if [ -z "$(USER)" ]; then echo "ERROR: pass USER=<name> (e.g. make deploy USER=chase)"; exit 1; fi
	@if [ -z "$(call user_dir,$(USER))" ]; then \
	  echo "ERROR: no values.yaml for '$(USER)' under deployments/, users-private/, or .users/ (run 'make users-sync' to fetch GitOps config)"; exit 1; fi

new-user: ## Scaffold a private workspace (USER=<name>); generates values.yaml + cookieSecret + checklist
	@if [ -z "$(USER)" ]; then echo "ERROR: pass USER=<name> (e.g. make new-user USER=chase)"; exit 1; fi
	@./scripts/new-user.sh $(USER)

# GitOps workspace-config repo (host/path, no scheme) — the unifying store the
# controller's provisioner also pushes to. Kept out of this public Makefile:
# resolved from the gitignored controller values, or override with KC_USERS_REPO.
USERS_DIR := .users
# workspace-controller config, resolved like a workspace's: a local
# users-private/_controller/ override wins, else the GitOps checkout's copy.
# Secrets resolve separately, so values can live in GitOps while secrets/
# stays local.
CONTROLLER_VALUES := $(firstword $(wildcard users-private/_controller/values.yaml $(USERS_DIR)/users-private/_controller/values.yaml))
CONTROLLER_SECRETS_DIR := $(firstword $(wildcard users-private/_controller/secrets $(USERS_DIR)/users-private/_controller/secrets))
USERS_REPO ?= $(KC_USERS_REPO)
ifeq ($(USERS_REPO),)
USERS_REPO := $(shell awk '/^[[:space:]]*gitops:/{f=1} f&&/repo:/{print $$2; exit}' $(CONTROLLER_VALUES) </dev/null 2>/dev/null)
endif

users-sync: ## Clone/pull the GitOps workspace-config repo into .users/ (set KC_USERS_REPO or _controller provision.gitops.repo)
	@if [ -z "$(USERS_REPO)" ]; then \
	  echo "ERROR: GitOps repo unknown. Set KC_USERS_REPO=github.com/<org>/<repo>.git,"; \
	  echo "       or provision.gitops.repo in users-private/_controller/values.yaml."; exit 1; fi
	@if [ -d $(USERS_DIR)/.git ]; then \
	  echo "Pulling latest workspace config into $(USERS_DIR)/ ..."; \
	  git -C $(USERS_DIR) pull --ff-only; \
	else \
	  echo "Cloning $(USERS_REPO) into $(USERS_DIR)/ ..."; \
	  git clone https://$(USERS_REPO) $(USERS_DIR); \
	fi

validate-user: ## Pre-deploy sanity check (USER=<name>); placeholders, DNS, cluster prereqs
	@if [ -z "$(USER)" ]; then echo "ERROR: pass USER=<name> (e.g. make validate-user USER=chase)"; exit 1; fi
	@./scripts/validate-user.sh $(USER)

deploy: require-user validate-user ## Deploy any user's workspace (USER=<name>); auto-finds values.yaml + secrets
	@echo "Deploying $(USER)'s workspace into namespace $(call ws_namespace,$(USER)) from $(call values_file,$(USER))..."
	@# Per-#103: create+label the tenant namespace and seed the shared prereqs
	@# (regcred image-pull Secret, then the base-infra kaniko-wrapper ConfigMap
	@# the pod mounts) BEFORE the workspace chart lands.
	@./scripts/ensure-workspace-namespace.sh "$(call ws_namespace,$(USER))" "$(USER)" "$(REGCRED_SRC_NAMESPACE)"
	helm upgrade base-infrastructure ./charts/base-infrastructure \
		--namespace $(call ws_namespace,$(USER)) \
		--set namespace=$(call ws_namespace,$(USER)) \
		--install
	helm upgrade $(USER)-workspace ./charts/workspace \
		-f $(call values_file,$(USER)) \
		$(call secret_flags,$(USER)) \
		--namespace $(call ws_namespace,$(USER)) \
		--install \
		--wait \
		--timeout 8m

logs: require-user ## Tail logs for any user's workspace (USER=<name>)
	kubectl logs -f -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide

shell: require-user ## Shell into any user's workspace (USER=<name>)
	kubectl exec -it -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide -- /bin/bash

test: require-user ## Sanity-test any user's workspace (USER=<name>)
	@echo "Testing $(USER)'s workspace..."
	@kubectl exec -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide -- node --version
	@kubectl exec -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide -- yarn --version
	@kubectl exec -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide -- gh --version | head -1
	@kubectl exec -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide -- code-server --version | head -1
	@kubectl exec -n $(call ws_namespace,$(USER)) deployment/ws-$(USER) -c ide -- ante --version | head -1

rollback: require-user ## Rollback any user's workspace (USER=<name>)
	helm rollback $(USER)-workspace --namespace $(call ws_namespace,$(USER))

# Permanently delete a workspace AND its home volume. Operates purely on
# cluster resources by name ($(USER)-workspace / ws-$(USER)-home), so it also
# cleans up orphans whose users-private/<name>/ dir is already gone — that's
# why it deliberately does NOT depend on require-user (no values dir needed).
# Guard: you must retype the workspace name at the prompt before anything is
# touched. Cluster-only: the GitHub OAuth App and the workspace's config in the
# GitOps repo survive — see `make forget-user` for the latter.
#
# Every destructive step is checked. A step that fails (a dropped API connection
# mid-run will do it) marks the run INCOMPLETE and exits non-zero rather than
# printing "Done." over a namespace that is still standing.
delete-user: ## Delete a workspace + its PVC/DATA (USER=<name>); retype the name to confirm
	@if [ -z "$(USER)" ] || [ "$(origin USER)" = "environment" ]; then \
	  echo "ERROR: pass USER=<name> explicitly on the command line (e.g. make delete-user USER=oldname)."; \
	  echo "       (\$$USER is also your shell login name, so it is ignored here to avoid deleting the wrong workspace.)"; \
	  exit 1; \
	fi
	@echo "WARNING: permanently deletes workspace '$(USER)' from namespace '$(call ws_namespace,$(USER))':"
	@echo "  helm release : $(USER)-workspace"
	@echo "  PVC + DATA   : ws-$(USER)-home   (IRREVERSIBLE — the home volume is destroyed)"
	@echo "  namespace    : $(call ws_namespace,$(USER))   (deleted last — removes any leftover objects)"
	@echo "  + all pods / services / ingress / configmaps / secrets in that namespace"
	@printf "Type the workspace name '%s' to confirm: " "$(USER)"
	@read confirm; \
	if [ "$$confirm" != "$(USER)" ]; then echo "Aborted — input did not match '$(USER)'."; exit 1; fi; \
	ns=$(call ws_namespace,$(USER)); \
	rc=0; \
	echo "==> helm uninstall $(USER)-workspace"; \
	if out=$$(helm uninstall $(USER)-workspace --namespace $$ns 2>&1); then \
	  echo "$$out"; \
	else \
	  case "$$out" in \
	    *"not found"*) echo "    no release to uninstall (expected when clearing an orphan)";; \
	    *) echo "$$out"; echo "    FAILED: helm uninstall"; rc=1;; \
	  esac; \
	fi; \
	echo "==> deleting PVC ws-$(USER)-home (and its underlying volume)"; \
	kubectl delete pvc ws-$(USER)-home --namespace $$ns --ignore-not-found \
	  || { echo "    FAILED: could not delete PVC ws-$(USER)-home"; rc=1; }; \
	if [ "$$ns" != "$(NAMESPACE)" ]; then \
	  echo "==> deleting the per-workspace namespace $$ns (removes all remaining objects)"; \
	  kubectl delete namespace $$ns --ignore-not-found \
	    || { echo "    FAILED: could not delete namespace $$ns"; rc=1; }; \
	  if kubectl get namespace $$ns >/dev/null 2>&1; then \
	    echo "    FAILED: namespace $$ns is still present after the delete"; rc=1; \
	  fi; \
	else \
	  echo "==> deleting leftover secrets (TLS + basic-auth, if present)"; \
	  kubectl delete secret $(USER)-dev-scalebase-io-tls $(USER)-basic-auth --namespace $$ns --ignore-not-found \
	    || { echo "    FAILED: could not delete leftover secrets"; rc=1; }; \
	fi; \
	if [ $$rc -ne 0 ]; then \
	  echo; \
	  echo "INCOMPLETE — '$(USER)' was NOT fully removed (see FAILED above)."; \
	  echo "Re-running is safe: every step above is idempotent."; \
	  exit 1; \
	fi; \
	python3 scripts/cleanup-dex-identity.py "$(USER)" || exit 1; \
	echo "Done. '$(USER)' removed from the cluster."; \
	echo; \
	echo "NOTE: the GitHub OAuth App is untouched — delete it by hand unless you are reusing it."; \
	echo "NOTE: the GitOps config users-private/$(USER)/ is untouched, and that is load-bearing:"; \
	echo "      while it exists the controller console reports configExists for $(USER), SKIPS"; \
	echo "      the OAuth credential form on the next provision, and redeploys the saved"; \
	echo "      clientId. If that OAuth App was deleted or rotated, the rebuilt workspace comes"; \
	echo "      back against dead credentials. To force a fresh prompt:"; \
	echo "        make forget-user USER=$(USER)"

# Drop a workspace's saved config from the GitOps store. delete-user is
# cluster-only; the controller keeps values.yaml + secrets/oauth2.yaml for every
# workspace in the GitOps repo, and gitops_config_exists() in controller.py turns
# that copy into the console's `configExists` flag — which makes the UI skip the
# OAuth credential form and deploy straight from the saved clientId. Run this
# whenever the OAuth App behind a workspace is deleted or rotated, otherwise the
# next provision silently rebuilds against dead credentials.
#
# The whole body runs in ONE shell: the nothing-to-do path exits 0, and make
# would simply continue to the next recipe line if the guards were split across
# separate @-lines.
forget-user: ## Drop a workspace's saved config from the GitOps repo (USER=<name>); forces fresh OAuth creds next provision
	@if [ -z "$(USER)" ] || [ "$(origin USER)" = "environment" ]; then \
	  echo "ERROR: pass USER=<name> explicitly on the command line (e.g. make forget-user USER=oldname)."; \
	  echo "       (\$$USER is also your shell login name, so it is ignored here to avoid clearing the wrong workspace.)"; \
	  exit 1; \
	fi; \
	if [ ! -d $(USERS_DIR)/.git ]; then \
	  echo "ERROR: $(USERS_DIR)/ is not a checkout of the GitOps repo — run 'make users-sync' first."; \
	  exit 1; \
	fi; \
	if [ ! -d $(USERS_DIR)/users-private/$(USER) ]; then \
	  echo "Nothing to do: $(USERS_DIR)/users-private/$(USER)/ does not exist."; \
	  exit 0; \
	fi; \
	echo "WARNING: removes '$(USER)' from the GitOps repo and pushes the deletion:"; \
	echo "  users-private/$(USER)/values.yaml"; \
	echo "  users-private/$(USER)/secrets/    (OAuth client id + secret)"; \
	echo "The next provision of '$(USER)' will prompt for a fresh GitHub OAuth App."; \
	printf "Type the workspace name '%s' to confirm: " "$(USER)"; \
	read confirm; \
	if [ "$$confirm" != "$(USER)" ]; then echo "Aborted — input did not match '$(USER)'."; exit 1; fi; \
	git -C $(USERS_DIR) pull --ff-only && \
	git -C $(USERS_DIR) rm -r --quiet users-private/$(USER) && \
	git -C $(USERS_DIR) commit -q -m "clear $(USER) workspace config" && \
	git -C $(USERS_DIR) push -q && \
	echo "Done. '$(USER)' config removed from the GitOps repo."

# =============================================================================
# Per-workspace namespace migration (#103)
# =============================================================================
# Move existing workspaces out of the shared control-plane namespace into their
# own ws-<user> namespace. Wraps scripts/migrate-user-namespace.sh.
#
#   make migrate-user USER=<name>              # copy the home volume only (safe, reversible)
#   make migrate-user USER=<name> CUTOVER=1    # + repoint values.yaml & deploy into ws-<name>
#   make migrate-user USER=<name> DECOMMISSION=1  # + delete the old copy (destructive)
#   make migrate-user USER=<name> DRY_RUN=1    # print every action, touch nothing
#   make migrate-all [CUTOVER=1] [DECOMMISSION=1] [SRC=coder]  # every workspace in SRC
#
# Migrate-all discovers every ws-<user> Deployment currently in SRC (default
# $(NAMESPACE)) and runs migrate-user for each. Start with a DRY_RUN=1 pass.
SRC ?= $(NAMESPACE)
MIGRATE_FLAGS = --src-namespace $(SRC) \
	$(if $(filter 1 true yes,$(DRY_RUN)),--dry-run,) \
	$(if $(filter 1 true yes,$(CUTOVER)),--cutover,) \
	$(if $(filter 1 true yes,$(DECOMMISSION)),--decommission,)

migrate-user: require-user ## Migrate one workspace to its own namespace (USER=<name> [CUTOVER=1] [DECOMMISSION=1] [DRY_RUN=1])
	@./scripts/migrate-user-namespace.sh "$(USER)" $(MIGRATE_FLAGS)

migrate-status: ## Show migration progress: which workspaces are in their own namespace vs still in SRC (default $(NAMESPACE))
	@echo "=== workspace namespace migration status (source: $(SRC)) ==="
	@kubectl get deploy -A -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.name}{"\n"}{end}' 2>/dev/null \
	  | awk -v src='$(SRC)' 'BEGIN{printf "  %-22s %-24s %s\n","USER","NAMESPACE","STATUS"} \
	      $$2 ~ /^ws-/ { user=substr($$2,4); ns=$$1; total++; \
	        if(ns==$$2){st="migrated"; mig++} \
	        else if(ns==src){st="PENDING (shared "src")"; pend++} \
	        else {st="other"; oth++} \
	        printf "  %-22s %-24s %s\n", user, ns, st } \
	      END{ if(total==0) print "  (no ws-* workspaces found)"; \
	           else printf "\n  %d migrated / %d pending / %d total\n", mig, pend, total }'

migrate-all: ## Migrate every workspace in SRC (default $(NAMESPACE)) to its own namespace ([CUTOVER=1] [DECOMMISSION=1] [DRY_RUN=1] [SRC=coder])
	@users="$$(kubectl get deploy -n $(SRC) -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null | sed -n 's/^ws-//p')"; \
	if [ -z "$$users" ]; then echo "No ws-* workspaces found in namespace '$(SRC)'."; exit 0; fi; \
	echo "Workspaces to migrate from '$(SRC)':"; echo "$$users" | sed 's/^/  - /'; \
	for u in $$users; do \
	  echo ""; echo "########## migrate $$u ##########"; \
	  ./scripts/migrate-user-namespace.sh "$$u" $(MIGRATE_FLAGS) || { echo "migrate $$u FAILED — stopping."; exit 1; }; \
	done; \
	echo ""; echo "migrate-all complete."

# =============================================================================
# Home-volume backup / restore (#579)
# =============================================================================
# The home PVC holds everything that isn't reproducible: project checkouts,
# ~/.credentials (SSH keys + every persisted tool login), .claude-memory and
# .claude-tasks. `helm.sh/resource-policy: keep` on the PVC stops OUR tooling
# from deleting it; it does nothing for storage failure, node loss or a stray
# `kubectl delete pvc`. These wrap scripts/backup-user.sh / restore-user.sh.
#
#   make backup-user USER=<name>                      # -> ~/.kube-coder/backups/<name>/ (override: KC_BACKUP_DIR)
#   make backup-user USER=<name> QUIESCE=1            # consistent (stops the pod)
#   make backup-user USER=<name> S3=s3://b/p S3_SECRET=aws-backup
#   make backup-user USER=<name> ENCRYPT_TO=<gpg-id>  # never store it plaintext
#   make restore-user USER=<name> ARCHIVE=<path|s3://…> [FORCE=1]
#   make backup-user USER=<name> DRY_RUN=1            # print, touch nothing
#
# THE ARCHIVE CONTAINS LIVE CREDENTIALS. Full guide + restore drill:
# docs/BACKUP_RESTORE.md.
BACKUP_FLAGS = \
	$(if $(filter 1 true yes,$(DRY_RUN)),--dry-run,) \
	$(if $(filter 1 true yes,$(QUIESCE)),--quiesce,) \
	$(if $(OUT),--out $(OUT),) \
	$(if $(S3),--s3 $(S3),) \
	$(if $(S3_SECRET),--s3-secret $(S3_SECRET),) \
	$(if $(ENCRYPT_TO),--encrypt-to $(ENCRYPT_TO),) \
	$(if $(NS),--namespace $(NS),)

RESTORE_FLAGS = \
	$(if $(filter 1 true yes,$(DRY_RUN)),--dry-run,) \
	$(if $(filter 1 true yes,$(FORCE)),--force,) \
	$(if $(S3_SECRET),--s3-secret $(S3_SECRET),) \
	$(if $(NS),--namespace $(NS),)

# Deliberately NOT gated on require-user: that also demands a local values.yaml,
# and a volume is worth backing up (and restoring) whether or not this checkout
# happens to hold the workspace's chart config. Disaster recovery must not
# depend on `make users-sync` having run.
backup-user: ## Archive a workspace's home volume (USER=<name> [QUIESCE=1] [OUT=path] [S3=s3://… S3_SECRET=name] [ENCRYPT_TO=gpg-id] [DRY_RUN=1])
	@if [ -z "$(USER)" ]; then echo "ERROR: pass USER=<name> (e.g. make backup-user USER=chase)"; exit 1; fi
	@./scripts/backup-user.sh "$(USER)" $(BACKUP_FLAGS)

restore-user: ## Restore a home volume from an archive (USER=<name> ARCHIVE=<path|s3://…> [FORCE=1] [DRY_RUN=1])
	@if [ -z "$(USER)" ]; then echo "ERROR: pass USER=<name> (e.g. make restore-user USER=chase ARCHIVE=…)"; exit 1; fi
	@if [ -z "$(ARCHIVE)" ]; then echo "ERROR: pass ARCHIVE=<path|s3://…> (e.g. make restore-user USER=$(USER) ARCHIVE=~/.kube-coder/backups/$(USER)/ws-$(USER)-home-20260801T120000Z.tar.gz)"; exit 1; fi
	@./scripts/restore-user.sh "$(USER)" "$(ARCHIVE)" $(RESTORE_FLAGS)

# =============================================================================
# Dashboard SPA (charts/workspace/web/)
# =============================================================================

WEB_DIR := charts/workspace/web

dashboard-web-install: ## Install SPA deps (yarn 1.22.x, node 20)
	cd $(WEB_DIR) && yarn install

dashboard-web: dashboard-web-install ## Build the new dashboard SPA → charts/workspace/web/dist
	cd $(WEB_DIR) && yarn build
	@echo ""
	@echo "Built dashboard SPA at $(WEB_DIR)/dist"
	@echo "To preview locally: DASHBOARD_DIST_DIR=$(PWD)/$(WEB_DIR)/dist python3 charts/workspace/server.py"

dashboard-web-test: dashboard-web-install ## Run SPA unit tests (Vitest)
	cd $(WEB_DIR) && yarn test --reporter=verbose

dashboard-web-clean: ## Remove SPA build artifacts
	rm -rf $(WEB_DIR)/dist $(WEB_DIR)/node_modules

# =============================================================================
# Mobile app (mobile/  — Expo / React Native, built & shipped via EAS)
# =============================================================================

MOBILE_DIR := mobile

mobile-install: ## Install mobile app deps (Expo SDK, npm)
	cd $(MOBILE_DIR) && npm install

mobile-typecheck: mobile-install ## Type-check the mobile app (tsc --noEmit)
	cd $(MOBILE_DIR) && npm run typecheck

mobile-web: mobile-install ## Run the app in a browser (react-native-web)
	cd $(MOBILE_DIR) && npm run web

mobile-ios: mobile-install ## Run the app in the iOS Simulator via Expo Go
	cd $(MOBILE_DIR) && npm run ios

mobile-android: mobile-install ## Run the app in the Android emulator via Expo Go
	cd $(MOBILE_DIR) && npm run android

# Expose a running workspace's Bearer API (BrowserHandler on 6080) to localhost
# so the mobile app can connect without a public host — the path for a local
# minikube workspace, or any cluster, when you don't want to use the public DNS.
mobile-forward: ## Port-forward a workspace's API (6080) to localhost for the app (USER=<name>)
	@if [ -z "$(USER)" ]; then echo "ERROR: pass USER=<name> (e.g. make mobile-forward USER=imran)"; exit 1; fi
	@echo "Forwarding http://localhost:6080 -> ws-$(USER) (namespace $(call ws_namespace,$(USER)), context $$(kubectl config current-context))"
	@echo "  App host:  http://localhost:6080 (iOS simulator)  |  http://<your-Mac-LAN-IP>:6080 (physical device / Android emulator)"
	@echo "  API token: kubectl -n $(call ws_namespace,$(USER)) exec deploy/ws-$(USER) -c ide -- cat /home/dev/.claude-tasks/.api-token"
	kubectl -n $(call ws_namespace,$(USER)) port-forward svc/ws-$(USER) 6080:6080

mobile-export-web: mobile-install ## Export the demo/mock web build → mobile/dist
	cd $(MOBILE_DIR) && npm run export:web

mobile-screenshots: mobile-install ## Capture store-sized screenshots → ios-assets/ + android-assets/
	cd $(MOBILE_DIR) && npx playwright install chromium >/dev/null 2>&1 || true
	cd $(MOBILE_DIR) && npm run screenshots
	@echo ""
	@echo "Screenshots written to ios-assets/ and android-assets/"

mobile-android-screenshots: mobile-install ## Capture Play Store screenshots only → android-assets/ (leaves ios-assets/ alone)
	cd $(MOBILE_DIR) && npx playwright install chromium >/dev/null 2>&1 || true
	cd $(MOBILE_DIR) && SCREENSHOT_PLATFORM=android npm run screenshots

# Cloud builds via EAS. Requires `eas login` once (or EXPO_TOKEN in CI) and an
# EAS project (`eas init`, or EAS_PROJECT_ID + EAS_OWNER env vars). iOS is built
# on EAS macOS workers, so no local Mac is needed to produce the .ipa.
# Bumps the app version only if App Store Connect has closed it (needs
# mobile/fastlane/.env and mobile-fastlane-install). Bumps are left uncommitted.
mobile-ensure-ios-version: ## Bump mobile/app.config.ts if App Store Connect has closed its version
	cd $(MOBILE_DIR) && set -a && . ./fastlane/.env && set +a && bundle exec ruby scripts/ensure-ios-version.rb

mobile-build: mobile-typecheck mobile-ensure-ios-version ## EAS production build for iOS + Android
	cd $(MOBILE_DIR) && npx eas-cli build --profile production --platform all

mobile-build-ios: mobile-typecheck mobile-ensure-ios-version ## EAS production build, iOS only (.ipa)
	cd $(MOBILE_DIR) && npx eas-cli build --profile production --platform ios

mobile-build-android: mobile-typecheck ## EAS production build, Android only (.aab)
	cd $(MOBILE_DIR) && npx eas-cli build --profile production --platform android

mobile-submit-ios: ## Upload the latest iOS production build to App Store Connect
	cd $(MOBILE_DIR) && npx eas-cli submit --profile production --platform ios

mobile-submit-android: ## Upload the latest Android production build to Google Play (internal track, per eas.json)
	cd $(MOBILE_DIR) && npx eas-cli submit --profile production --platform android

# App Store / Play *listing* automation via fastlane (deliver + supply) —
# metadata text + screenshots only; EAS still builds & uploads the binary.
# Requires credentials in mobile/fastlane/.env (copy from .env.example). Run
# mobile-fastlane-install once. Listing copy lives in mobile/fastlane/metadata/,
# screenshots in ios-assets/ + android-assets/ (regenerate with
# `make mobile-screenshots`).
mobile-fastlane-install: ## Install fastlane for the mobile app (bundler, local vendor/)
	# --path installs into the repo-local vendor/bundle (no sudo, no global
	# gems) and works on both Bundler 1.x (macOS system ruby) and 2.x, unlike
	# `bundle config set --local path`, which only exists in 2.x.
	cd $(MOBILE_DIR) && bundle install --path vendor/bundle

mobile-metadata: ## Push App Store listing TEXT to App Store Connect (no screenshots, no binary)
	cd $(MOBILE_DIR) && bundle exec fastlane ios metadata

mobile-metadata-text: ## Alias of mobile-metadata — App Store listing text only
	cd $(MOBILE_DIR) && bundle exec fastlane ios metadata_text

mobile-ios-screenshots: ## Sync ios-assets/ screenshots to the App Store listing (deterministic — deletes then uploads each device's PNGs, no deliver dupes)
	cd $(MOBILE_DIR) && set -a && . ./fastlane/.env && set +a && bundle exec ruby scripts/sync-ios-screenshots.rb

mobile-ios-listing: ## Recapture iOS screenshots and upload them to the next App Store version (stops first if that version is already submitted)
	cd $(MOBILE_DIR) && set -a && . ./fastlane/.env && set +a && bundle exec ruby scripts/sync-ios-screenshots.rb --check
	SCREENSHOT_PLATFORM=ios $(MAKE) mobile-screenshots
	$(MAKE) mobile-ios-screenshots

mobile-metadata-download: ## Pull the live App Store listing into mobile/fastlane/metadata/
	cd $(MOBILE_DIR) && bundle exec fastlane deliver download_metadata

mobile-play-metadata: ## Push Play Store listing text + screenshots to Google Play (no binary)
	cd $(MOBILE_DIR) && bundle exec fastlane android metadata

mobile-play-metadata-text: ## Push only the Play Store listing text (no screenshots, no binary)
	cd $(MOBILE_DIR) && bundle exec fastlane android metadata_text

mobile-play-metadata-download: ## Pull the live Play Store listing into mobile/fastlane/metadata/android/
	cd $(MOBILE_DIR) && bundle exec fastlane supply init --package-name app.kubecoder.mobile \
		--json_key "$${SUPPLY_JSON_KEY:-play-service-account.json}"

mobile-clean: ## Remove mobile build artifacts and deps
	rm -rf $(MOBILE_DIR)/dist $(MOBILE_DIR)/node_modules $(MOBILE_DIR)/.expo \
		$(MOBILE_DIR)/vendor $(MOBILE_DIR)/.bundle $(MOBILE_DIR)/fastlane/screenshots \
		$(MOBILE_DIR)/fastlane/metadata/android/en-US/images

# =============================================================================
# Memory database — developer utilities
# =============================================================================
# /home/dev/.claude-memory/memory.db is LIVE shared state inside a workspace:
# the dashboard's Memory tab, the MCP server and every concurrent agent write
# it. Schema/migration work belongs on a throwaway copy, never on that file
# (#599). This target makes the copy; memory/store.py reads $KC_MEMORY_DB, so
# pointing your work at it is one export.

memory-db-copy: ## Copy the live memory DB to a throwaway path (DEST=<path> optional); source opened read-only
	@./scripts/memory-db-copy.sh $(DEST)

# The Feed log and the push token store are live shared state too: a test that
# reaches FeedManager.emit() with the default paths writes the workspace's Feed
# and pages whoever registered a phone there (#685). The trigger run ledger
# (#91) is a third: a test that fires a webhook or a cron appends to the
# workspace's real trigger history. The fourth is Claude Code's own config:
# every test that launches a Build pre-answers its dialogs, and the auto-mode
# answer there is global (#762). Tests isolate themselves
# (tests/live_state.py); these targets are the safety net for one that forgets,
# pointing $KC_FEED_DIR / $KC_PUSH_DIR / $KC_TRIGGER_RUNS_DIR /
# $KC_CLAUDE_CONFIG_PATH / $KC_MEMORY_DB at a throwaway directory for the run.
# $KC_MEMORY_DB matters most: a run in a workspace otherwise opens the live
# memory database and applies any new migration to it (#599, #955).
# Both test targets run offline (#1147): tests/dns_guard.py refuses any real DNS
# lookup and fails the run naming the test that tried, and KEEPER_CONTROL_URL is
# cleared so a run inside a workspace pod never pushes to the live keeper.
python-tests: ## Run server.py unit + integration tests
	tmp=$$(mktemp -d) && cd charts/workspace && \
	  KC_FEED_DIR=$$tmp/feed KC_PUSH_DIR=$$tmp/push \
	  KC_SPEND_CAPS_DIR=$$tmp/spend-caps \
	  KC_PROVIDER_KEYS_FILE=$$tmp/provider-keys.json \
	  KC_TRIGGER_RUNS_DIR=$$tmp/trigger-runs \
	  KC_PUBLISH_DIR=$$tmp/publish \
	  KC_CLAUDE_CONFIG_PATH=$$tmp/claude.json \
	  KC_MEMORY_DB=$$tmp/memory.db \
	  KEEPER_CONTROL_URL= \
	  python3 -m tests.dns_guard discover -s tests -p '*_test.py' -v; \
	  rc=$$?; rm -rf "$$tmp"; exit $$rc

python-coverage: ## Run Python tests with coverage report
	tmp=$$(mktemp -d) && cd charts/workspace && \
	  KC_FEED_DIR=$$tmp/feed KC_PUSH_DIR=$$tmp/push \
	  KC_SPEND_CAPS_DIR=$$tmp/spend-caps \
	  KC_PROVIDER_KEYS_FILE=$$tmp/provider-keys.json \
	  KC_TRIGGER_RUNS_DIR=$$tmp/trigger-runs \
	  KC_PUBLISH_DIR=$$tmp/publish \
	  KC_CLAUDE_CONFIG_PATH=$$tmp/claude.json \
	  KC_MEMORY_DB=$$tmp/memory.db \
	  KEEPER_CONTROL_URL= \
	  coverage run -m tests.dns_guard discover -s tests -p '*_test.py' -v && coverage report && coverage html; \
	  rc=$$?; rm -rf "$$tmp"; exit $$rc

dashboard-web-coverage: dashboard-web-install ## Run SPA tests with coverage report
	cd $(WEB_DIR) && yarn test:coverage

test-coverage: ## Run tests with terminal coverage summary
	@echo "=== Running Frontend Tests with Coverage ==="
	@cd $(WEB_DIR) && yarn test:coverage 2>&1 | tail -20
	@echo ""
	@echo "=== Running Backend Tests with Coverage ==="
	@cd charts/workspace && coverage run -m unittest discover -s tests -p '*_test.py' -v > /dev/null 2>&1 && coverage report

coverage: ## Run all tests with comprehensive coverage reports and HTML output
	@./scripts/coverage-report.sh

keeper-test: ## Run the always-on keeper's Go tests (gofmt, vet, race; #728)
	@test -z "$$(gofmt -l keeper/)" || { gofmt -l keeper/; echo "gofmt needed"; exit 1; }
	cd keeper && go vet ./... && go test -race -count=1 ./...

# Same gate as keeper-test, but run inside WSL. The race detector needs CGO,
# CGO needs a 64-bit gcc, and the gcc on a Windows box is usually 32-bit — so
# on Windows `make keeper-test` cannot build the race leg at all and the
# keeper's concurrency ends up only ever checked in CI. Unnecessary on Linux
# and macOS, where keeper-test already runs it. See the script's header.
keeper-test-race: ## Run the keeper's gofmt+vet+race gate inside WSL (Windows dev boxes)
	@command -v wsl.exe >/dev/null 2>&1 || { \
	  echo 'wsl.exe not found; on Linux/macOS run: make keeper-test' >&2; exit 1; }
# wsl.exe starts in the translated current directory, so the relative path
# needs no /mnt conversion. MSYS_NO_PATHCONV stops Git Bash rewriting it.
	@MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' wsl.exe -u root -- \
	  bash ./scripts/keeper-test-wsl.sh

test-all-units: dashboard-web-test python-tests controller-web-test controller-python-tests ## Run dashboard SPA + server.py + controller SPA + controller.py tests

# Roll a user's workspace onto the CURRENT RELEASE image. `make ship USER=<x>`
# does NOT build — it repins the user's values.yaml image.tag to the release
# tag ($(IMAGE_NAME)-$(VERSION), built + pushed ONCE by `make release`), then
# `make deploy` + a forced rollout so the pod re-pulls BOTH delivery paths:
#   1. Docker image  (SPA bundle in /opt/dashboard-dist, Claude/OpenCode CLIs,
#                     base apt packages, …) — via the new release image tag.
#   2. ConfigMap     (server.py, mcp_*.py, dashboard.html, harness.py, …)
#                    — via helm upgrade (checksum annotated on the deployment).
# The forced rollout matters because when only the image tag moved (configmap
# unchanged) helm sees no diff and wouldn't otherwise restart the pod.
#
# This keeps the per-user gitops pin and the repo's release VERSION in lockstep:
# shipping a user always means "put them on the release the repo declares",
# never silently rebuild current HEAD onto whatever (possibly stale, possibly
# immutable) tag the user happened to pin — the old footgun that could clobber
# an immutable devlaptop-vX.Y.Z release tag.
#
#   - Need to (re)build the image?      make release VERSION=vX.Y.Z   (or make push)
#   - Only touched server.py / config?  make ship-config USER=<x>
#
# The values.yaml edit is left UNCOMMITTED so you can review then commit/push it
# to the gitops repo (per-user files live in the .users/ checkout of
# kube-coder-users).
# Usage:  make ship USER=<name>
ship: require-user validate-user ## Roll a user onto release image devlaptop-$(VERSION): repin values.yaml + deploy + roll, NO rebuild (USER=<name>)
	@vf="$(call values_file,$(USER))"; tag="$(IMAGE_NAME)-$(VERSION)"; \
	if [ -z "$$vf" ] || [ ! -f "$$vf" ]; then \
	  echo "ERROR: no values.yaml found for $(USER)."; exit 1; \
	fi; \
	if ! grep -Eq '^[[:space:]]*tag:[[:space:]]*devlaptop-' "$$vf"; then \
	  echo "ERROR: no 'tag: devlaptop-*' line in $$vf to repin."; exit 1; \
	fi; \
	if ! docker manifest inspect "$(REGISTRY):$$tag" >/dev/null 2>&1; then \
	  echo "ERROR: image $(REGISTRY):$$tag is not in the registry."; \
	  echo "       Cut the release first: make release VERSION=$(VERSION)  (or make push)."; \
	  exit 1; \
	fi; \
	cur="$$(awk '/^image:/{i=1;next} i&&/^[^[:space:]]/{exit} i&&/^[[:space:]]*tag:[[:space:]]*/{print $$2}' "$$vf")"; \
	echo "==> Shipping $(USER): repin $$cur -> $$tag in $$vf (no rebuild)"; \
	sed -i.bak -E "s|^([[:space:]]*tag:[[:space:]]*)devlaptop-.*|\1$$tag|" "$$vf" && rm -f "$$vf.bak"
	@$(MAKE) --no-print-directory deploy USER=$(USER)
	@echo "Forcing rollout restart so $(USER)'s pod re-pulls the image..."
	kubectl rollout restart deployment/ws-$(USER) -n $(call ws_namespace,$(USER))
	kubectl rollout status deployment/ws-$(USER) -n $(call ws_namespace,$(USER)) --timeout=180s
	@echo "NOTE: image.tag in $(call values_file,$(USER)) is UNCOMMITTED — commit + push it to the gitops repo to persist the pin."

.PHONY: roll-fleet
roll-fleet: ## Ship every RUNNING workspace (or USERS="a b") onto devlaptop-$(VERSION), PARALLEL=3 at a time; verifies each
	@PARALLEL=$${PARALLEL:-3} VERSION=$(VERSION) MAKE="$(MAKE)" scripts/roll-workspaces.sh $(USERS)

# Stop / start a workspace pod without touching the helm release. PVC + secrets +
# ingress + cookieSecret all stay; just the pod is gone. Reversible.
stop: require-user ## Scale a user's pod to 0 — turns off the workspace, preserves data (USER=<name>)
	@echo "Scaling ws-$(USER) to 0 replicas (workspace is being turned off)..."
	kubectl scale deployment/ws-$(USER) -n $(call ws_namespace,$(USER)) --replicas=0
	kubectl get deployment/ws-$(USER) -n $(call ws_namespace,$(USER))

start: require-user ## Scale a user's pod back to 1 — turns on a previously stopped workspace (USER=<name>)
	@echo "Scaling ws-$(USER) back to 1 replica..."
	kubectl scale deployment/ws-$(USER) -n $(call ws_namespace,$(USER)) --replicas=1
	kubectl rollout status deployment/ws-$(USER) -n $(call ws_namespace,$(USER)) --timeout=180s

# Just the configmap path — refreshes server.py + dashboard.html in the pod
# without rebuilding the Docker image. Faster than `make ship` for backend
# changes; doesn't pick up SPA/Dockerfile changes (use `ship` for those).
ship-config: require-user deploy ## Helm upgrade only — for server.py / configmap changes (USER=<name>)
	@echo "Forcing rollout in case the configmap checksum didn't change..."
	kubectl rollout restart deployment/ws-$(USER) -n $(call ws_namespace,$(USER))
	kubectl rollout status deployment/ws-$(USER) -n $(call ws_namespace,$(USER)) --timeout=180s

# Cut a release end-to-end: bump versions, build+push the matching
# devlaptop-<VERSION> image, commit, tag, and (after a y/N confirm) push +
# publish the GitHub release. VERSION must be passed on the command line
# (e.g. make release VERSION=v1.3.0); the bare 'v' is optional. Optional
# NOTES=<file> supplies release notes (otherwise GitHub auto-generates them).
# Does NOT redeploy workspaces — see the follow-up command it prints.
release: ## Cut a release (VERSION=x.y.z [NOTES=path]); bumps versions, builds+pushes image, tags, publishes
	@if [ "$(origin VERSION)" != "command line" ]; then \
	  echo "ERROR: pass VERSION=<x.y.z> on the command line (e.g. make release VERSION=v1.3.0)."; \
	  echo "       (VERSION has a default in this Makefile, so it must be set explicitly to release.)"; \
	  exit 1; \
	fi
	@./scripts/release.sh "$(VERSION)" "$(NOTES)"

# =============================================================================
# workspace-controller (charts/workspace-controller/) — admin console that
# lists every workspace in the namespace and starts/stops them. Deployed ONCE
# per namespace (not per user). Reuses the coder image (python3 + kubectl);
# controller.py and the built SPA both ship via ConfigMap, so the whole app
# uses the fast config-only path — no second image build.
#
# One-time prerequisites (mirror new-user.sh; cert-manager won't issue TLS
# until DNS resolves and the OAuth callback must match the host exactly):
#   - a DNS host for the console (controller.host)
#   - a DEDICATED GitHub OAuth App, callback https://<host>/oauth2/callback
#   - a 32-char cookieSecret: openssl rand -base64 64 | tr -d '\n=+/' | head -c 32
#   - oauth2.githubUsers — the admin allowlist; THIS is the access gate
# Put these in users-private/_controller/values.yaml (gitignored), or commit
# it to the GitOps repo as users-private/_controller/values.yaml (read from
# .users/ after `make users-sync`; a local file wins). Any
# users-private/_controller/secrets/*.yaml are merged in too — keep those local.
# =============================================================================
.PHONY: controller-web controller-web-install controller-web-test controller-python-tests controller-tests deploy-controller ship-controller-config controller-dev require-controller

WC_DIR := charts/workspace-controller
WC_WEB_DIR := $(WC_DIR)/web
controller_secret_flags = $(foreach f,$(wildcard $(CONTROLLER_SECRETS_DIR)/*.yaml),-f $(f))

controller-web-install: ## Install controller SPA deps (yarn, node 20)
	cd $(WC_WEB_DIR) && yarn install

controller-web-test: controller-web-install ## Run controller SPA unit tests (Vitest)
	cd $(WC_WEB_DIR) && yarn test --reporter=verbose

controller-python-tests: ## Run controller.py unit tests (stdlib unittest, no cluster)
	cd $(WC_DIR) && python3 -m unittest discover -s tests -p '*_test.py' -v

controller-tests: controller-web-test controller-python-tests ## Run both controller test suites

# vite-plugin-singlefile emits one self-contained index.html; copy it into the
# chart (web-dist/) where Helm's .Files.Get can read it for the ConfigMap. The
# size guard catches the day the bundle outgrows the 1 MiB ConfigMap limit.
controller-web: controller-web-install ## Build controller SPA → chart web-dist/ (single inlined index.html)
	cd $(WC_WEB_DIR) && yarn build
	@bytes=$$(wc -c < $(WC_DIR)/web-dist/index.html); \
	echo "Built controller SPA: $$bytes bytes (ConfigMap limit ~1048576)"; \
	if [ $$bytes -gt 1000000 ]; then \
	  echo "WARNING: SPA is near the 1 MiB ConfigMap limit — switch to image-baked delivery."; fi

require-controller:
	@if [ -z "$(CONTROLLER_VALUES)" ]; then \
	  echo "ERROR: no controller values.yaml in users-private/_controller/ or $(USERS_DIR)/users-private/_controller/ (run 'make users-sync') — set controller.host, oauth2.{cookieSecret,clientId,clientSecret,githubUsers}. Schema: $(WC_DIR)/values.yaml"; exit 1; fi

deploy-controller: require-controller ## Helm upgrade the workspace-controller release
	@echo "Deploying workspace-controller from $(CONTROLLER_VALUES)..."
	helm upgrade workspace-controller ./$(WC_DIR) \
		-f $(CONTROLLER_VALUES) \
		$(controller_secret_flags) \
		--set controller.image.tag=$(IMAGE_NAME)-$(VERSION) \
		--namespace $(NAMESPACE) \
		--install \
		--wait \
		--timeout 5m

# Primary deploy path: rebuild SPA, helm upgrade, force-roll the pod.
ship-controller-config: controller-web deploy-controller ## Build SPA + deploy + roll the controller pod
	@echo "Forcing rollout in case the configmap checksum didn't change..."
	kubectl rollout restart deployment/workspace-controller -n $(NAMESPACE)
	kubectl rollout status deployment/workspace-controller -n $(NAMESPACE) --timeout=180s

# ---- Dex (opt-in public signup / workspace owner isolation, docs/DEX_SIGNUP.md) ----
# Values live in the GitOps checkout at users-private/_dex/values.yaml (schema:
# charts/dex/values.yaml). Credential Secrets (GitHub OAuth App, signup client)
# are created out of band in DEX_NAMESPACE and referenced by name.
DEX_NAMESPACE ?= dex
DEX_VALUES := $(firstword $(wildcard users-private/_dex/values.yaml $(USERS_DIR)/users-private/_dex/values.yaml))

.PHONY: dex-mtls deploy-dex
dex-mtls: ## Issue Dex gRPC mTLS certs via cert-manager (server in dex, client in controller ns)
	kubectl get namespace $(DEX_NAMESPACE) >/dev/null 2>&1 || kubectl create namespace $(DEX_NAMESPACE)
	kubectl apply -f deployments/dex-grpc-mtls.yaml
	kubectl -n $(DEX_NAMESPACE) wait certificate/dex-grpc --for=condition=Ready --timeout=120s
	kubectl -n $(NAMESPACE) wait certificate/dex-controller-client --for=condition=Ready --timeout=120s

deploy-dex: ## Helm upgrade the Dex release from users-private/_dex/values.yaml
	@if [ -z "$(DEX_VALUES)" ]; then \
	  echo "ERROR: no users-private/_dex/values.yaml (run 'make users-sync'). Schema: charts/dex/values.yaml"; exit 1; fi
	@echo "Deploying Dex from $(DEX_VALUES)..."
	helm upgrade dex ./charts/dex \
		-f $(DEX_VALUES) \
		--namespace $(DEX_NAMESPACE) \
		--create-namespace \
		--install \
		--wait \
		--timeout 5m

# Local dev: run controller.py against your kubeconfig. Listing is read-only
# and safe against the real cluster. Auth via a dev bearer token — in the
# browser set localStorage['kc.devToken']='devtoken' (or curl -H 'Authorization:
# Bearer devtoken'). Run `yarn --cwd $(WC_WEB_DIR) dev` in another shell for the UI.
controller-dev: ## Run controller.py locally (KUBECONFIG listing; dev bearer token)
	CONTROLLER_DEV_TOKEN=devtoken \
	CONTROLLER_DIST_DIR=$(PWD)/$(WC_DIR)/web-dist \
	NAMESPACE=$(NAMESPACE) \
	TRUSTED_PROXY=false \
	python3 $(WC_DIR)/controller.py

# Grafana for the kube-coder metrics (docs/grafana.md). The dashboards ship in
# the controller chart (grafanaDashboards.enabled); these targets only matter on
# a cluster with NO Grafana — they install the upstream grafana chart, already
# wired to a Prometheus datasource and to pick those dashboards up. Install it
# in the controller's namespace (the default) so its namespaced sidecar sees
# the dashboard ConfigMaps.
.PHONY: grafana grafana-forward grafana-password grafana-uninstall
GRAFANA_RELEASE ?= kube-coder-grafana
GRAFANA_NAMESPACE ?= $(NAMESPACE)
GRAFANA_PROMETHEUS_URL ?= http://prometheus-kube-prometheus-prometheus.default.svc:9090
# renovate: datasource=helm depName=grafana registryUrl=https://grafana.github.io/helm-charts
GRAFANA_CHART_VERSION ?= 10.5.15

grafana: ## Install a standalone Grafana with the kube-coder dashboards (GRAFANA_PROMETHEUS_URL=..., GRAFANA_NAMESPACE=...)
	helm repo add grafana https://grafana.github.io/helm-charts --force-update >/dev/null
	helm upgrade $(GRAFANA_RELEASE) grafana/grafana \
		--version $(GRAFANA_CHART_VERSION) \
		-f $(WC_DIR)/grafana/standalone-values.yaml \
		--set-string env.PROMETHEUS_URL=$(GRAFANA_PROMETHEUS_URL) \
		--namespace $(GRAFANA_NAMESPACE) --create-namespace \
		--install --wait --timeout 5m
	@echo ""
	@echo "Grafana is up. Dashboards appear once the workspace-controller chart runs with"
	@echo "grafanaDashboards.enabled=true in namespace $(GRAFANA_NAMESPACE) (grafanaDashboards.namespace)."
	@echo "  make grafana-password   # admin password"
	@echo "  make grafana-forward    # then open http://localhost:3000 (user: admin)"

grafana-forward: ## Port-forward the standalone Grafana to localhost:3000
	kubectl port-forward -n $(GRAFANA_NAMESPACE) svc/$(GRAFANA_RELEASE) 3000:80

grafana-password: ## Print the standalone Grafana admin password
	@kubectl get secret -n $(GRAFANA_NAMESPACE) $(GRAFANA_RELEASE) -o jsonpath='{.data.admin-password}' | base64 -d; echo

grafana-uninstall: ## Remove the standalone Grafana (dashboards stay with the controller chart)
	helm uninstall $(GRAFANA_RELEASE) --namespace $(GRAFANA_NAMESPACE)

# =============================================================================
# Local development — run kube-coder on a local single-node cluster
# =============================================================================
# No cloud dependencies: a locally-built image loaded into the cluster, plain
# HTTP, http basic auth, and the cluster-default storage class. Every command
# targets the local cluster's context EXPLICITLY (--context / --kube-context)
# so these never touch a real/remote cluster. Full guide: docs/local-development.md
#
# Three cluster backends, picked by LOCAL_DRIVER (#879, #1049):
#   minikube (default)  Docker Desktop/Engine + minikube — macOS, Linux, Intel
#   apple               Apple's `container cluster` — macOS 26 + Apple silicon,
#                       no Docker Desktop. Steps live in scripts/local-apple.sh;
#                       guide: docs/getting-started-apple-container-macos.md
#   kiri                Kiri (libracoder/kiri >= v0.3.1, opt-in) — lightweight
#                       single-node k3s across macOS, Linux, and Windows/WSL 2.
#                       Steps live in scripts/local-kiri.sh.
# Pass the same LOCAL_DRIVER to every local-* target of one cluster.
#
#   make local          # one-shot: start cluster, build+load image, deploy
#   make local-forward   # port-forward the ingress to localhost:8080 (blocking)
#   make local-info      # print the /etc/hosts line, URL, and credentials
#   make local-down      # remove the workspace (DELETE=1 also deletes the cluster)

LOCAL_DRIVER ?= minikube
ifeq ($(filter $(LOCAL_DRIVER),minikube apple kiri),)
$(error LOCAL_DRIVER must be 'minikube', 'apple', or 'kiri' (got '$(LOCAL_DRIVER)'))
endif
# Cluster name == kubectl context name. Each non-minikube driver gets its own
# default so it never collides with a minikube `kube-coder` context on the same
# machine. Override with LOCAL_PROFILE=<name>, on every local-* target.
ifeq ($(LOCAL_DRIVER),apple)
LOCAL_PROFILE     ?= kube-coder-apple
else ifeq ($(LOCAL_DRIVER),kiri)
LOCAL_PROFILE     ?= kiri
else
LOCAL_PROFILE     ?= kube-coder
endif
LOCAL_IMAGE       := kube-coder:local
# Which devlaptop/Dockerfile target `make local-build` builds (#1038): `full`
# (default — the image every deployed chart runs) or `core`, the lean one
# without the SDKs, code-server, T3 and the browser desktop. start.sh turns
# those services off on its own when their binaries are missing, so the same
# values file works for either: `make local LOCAL_IMAGE_TARGET=core`.
LOCAL_IMAGE_TARGET ?= full
LOCAL_KEEPER_IMAGE := kube-coder-keeper:local
LOCAL_VALUES      := deployments/local/values.yaml
LOCAL_HOST        := kube-coder.local
LOCAL_AUTH_SECRET := kube-coder-basic-auth
LOCAL_AUTH_USER   := admin
LOCAL_AUTH_PASS   := admin
LOCAL_RELEASE     := local-workspace
# The local workspace lives in its own namespace too (#103), matching the
# `namespace:` field in deployments/local/values.yaml.
LOCAL_NS          := ws-local
# Host arch -> docker platform. Native arm64 on Apple Silicon avoids emulation.
LOCAL_ARCH        := $(shell uname -m | sed 's/x86_64/amd64/; s/aarch64/arm64/')
# Bind every kubectl/helm call to the minikube context, never the current one.
LOCAL_KUBECTL     := kubectl --context $(LOCAL_PROFILE)
LOCAL_HELM        := helm --kube-context $(LOCAL_PROFILE)

# The apple backend's steps, with the settings they share with this file.
LOCAL_APPLE = LOCAL_PROFILE=$(LOCAL_PROFILE) LOCAL_IMAGE=$(LOCAL_IMAGE) \
	LOCAL_KEEPER_IMAGE=$(LOCAL_KEEPER_IMAGE) LOCAL_IMAGE_TARGET=$(LOCAL_IMAGE_TARGET) LOCAL_CNI=$(LOCAL_CNI) \
	LOCAL_CPUS=$(LOCAL_CPUS) LOCAL_MEMORY=$(LOCAL_MEMORY) \
	LOCAL_BUILD_CPUS=$(LOCAL_BUILD_CPUS) LOCAL_BUILD_MEMORY=$(LOCAL_BUILD_MEMORY) \
	bash scripts/local-apple.sh
LOCAL_KIRI = LOCAL_PROFILE=$(LOCAL_PROFILE) LOCAL_IMAGE=$(LOCAL_IMAGE) \
	LOCAL_KEEPER_IMAGE=$(LOCAL_KEEPER_IMAGE) LOCAL_IMAGE_TARGET=$(LOCAL_IMAGE_TARGET) \
	bash scripts/local-kiri.sh
# Pull policy. minikube: the image is loaded into the node and never pulled,
# so the values file's IfNotPresent (and Never for the keeper) is right.
# kiri: images are imported directly into k3s's embedded containerd via
# `ctr images import`, so Never prevents attempting to pull `:local` from Docker Hub.
# apple: --shared-image-store hands the node the Mac's local image, but with
# IfNotPresent a node keeps the copy it already has, so a rebuilt :local tag
# would be silently ignored even after the rollout restart. Always makes the
# node re-read the local store (it still never reaches a registry for a tag
# the local store has).
ifeq ($(LOCAL_DRIVER),apple)
local_pull_flags  := --set image.pullPolicy=Always
LOCAL_KEEPER_PULL := Always
else ifeq ($(LOCAL_DRIVER),kiri)
local_pull_flags  := --set image.pullPolicy=Never
LOCAL_KEEPER_PULL := Never
else
local_pull_flags  :=
LOCAL_KEEPER_PULL := Never
endif

local: local-up local-build local-secret local-deploy local-info ## Local one-shot: start the cluster (LOCAL_DRIVER=minikube|apple|kiri), build+load image, deploy, print access info

# NetworkPolicy enforcement: minikube's DEFAULT CNI accepts every
# NetworkPolicy object and enforces NONE of them. Nothing errors, nothing warns
# — `kubectl get networkpolicy` lists them and traffic they forbid flows
# anyway. So any test of a NetworkPolicy on a default local cluster passes
# without proving anything.
#
# Set LOCAL_CNI=calico to get a cluster that actually enforces them. Required
# for the keeper's isolation checks (#728: the workspace pod may reach the
# keeper's control port and nothing else). Costs a little start-up time and
# memory, which is why it is not the default.
#
#   make local-up LOCAL_CNI=calico
LOCAL_CNI ?=

local-up: ## Start the local cluster + nginx ingress (LOCAL_CNI=calico to enforce NetworkPolicy; LOCAL_DRIVER=minikube|apple|kiri)
ifeq ($(LOCAL_DRIVER),apple)
	$(LOCAL_APPLE) up
else ifeq ($(LOCAL_DRIVER),kiri)
	$(LOCAL_KIRI) up
else
	@command -v minikube >/dev/null || { echo "ERROR: minikube not found. Install it: 'brew install minikube' (macOS) or https://minikube.sigs.k8s.io/docs/start/"; exit 1; }
	minikube start -p $(LOCAL_PROFILE) --driver=docker --cpus=4 --memory=6g \
		$(if $(LOCAL_CNI),--cni=$(LOCAL_CNI),)
	minikube addons enable ingress -p $(LOCAL_PROFILE)
	# The keeper's idle-RSS budget (#728 is ≤ 20 MiB) is checked with
	# `kubectl top`, which needs this.
	minikube addons enable metrics-server -p $(LOCAL_PROFILE)
	@echo "Waiting for the ingress controller to be ready..."
	$(LOCAL_KUBECTL) -n ingress-nginx wait --for=condition=ready pod \
		-l app.kubernetes.io/component=controller --timeout=180s
	@if [ -z "$(LOCAL_CNI)" ]; then \
		echo ""; \
		echo "NOTE: this cluster uses minikube's default CNI, which IGNORES NetworkPolicy."; \
		echo "      Any NetworkPolicy assertion here passes without being enforced."; \
		echo "      For the real thing: make local-down DELETE=1 && make local-up LOCAL_CNI=calico"; \
	fi
endif

keeper-build-local: ## Build the always-on keeper image into the local cluster (#728)
ifeq ($(LOCAL_DRIVER),apple)
	$(LOCAL_APPLE) keeper-build
else ifeq ($(LOCAL_DRIVER),kiri)
	$(LOCAL_KIRI) keeper-build
else
	@echo "Building $(LOCAL_KEEPER_IMAGE) inside minikube..."
	# Same reasoning as local-build: the node's own builder, no host buildx.
	minikube image build -t $(LOCAL_KEEPER_IMAGE) -f keeper/Dockerfile -p $(LOCAL_PROFILE) .
	@echo ""
	@echo "Deploy it with:"
	@echo "  make local-deploy KEEPER=1"
endif

local-build: ## Build the workspace image for your host arch directly inside the local cluster (LOCAL_IMAGE_TARGET=core for the lean image)
ifeq ($(LOCAL_DRIVER),apple)
	$(LOCAL_APPLE) build
else ifeq ($(LOCAL_DRIVER),kiri)
	$(LOCAL_KIRI) build
else
	@echo "Building $(LOCAL_IMAGE) ($(LOCAL_IMAGE_TARGET) target) for linux/$(LOCAL_ARCH) inside minikube..."
	# Build INSIDE the minikube node rather than host `docker buildx ... --load`.
	# On Docker Desktop the docker-container buildx driver reliably hangs the
	# CLI *after* the image is written (the same post-build hang
	# scripts/buildx-push.sh wraps for `--push`) — `--load` and
	# `-o type=docker,dest=…` both wedge `make`. `minikube image build` uses the
	# node's own builder: no host buildx, no hang, and no separate image-load
	# copy (the image lands straight in the cluster). Honors .dockerignore.
	# `full` is the Dockerfile's last stage, so it needs no --build-opt.
	minikube image build -t $(LOCAL_IMAGE) -f devlaptop/Dockerfile -p $(LOCAL_PROFILE) \
		$(if $(filter-out full,$(LOCAL_IMAGE_TARGET)),--build-opt=target=$(LOCAL_IMAGE_TARGET),) .
endif

local-secret: ## Create the namespace + basic-auth secret (admin/admin) in the local cluster
	$(LOCAL_KUBECTL) create namespace $(LOCAL_NS) --dry-run=client -o yaml | $(LOCAL_KUBECTL) apply -f -
	@printf '%s:%s\n' "$(LOCAL_AUTH_USER)" "$$(openssl passwd -apr1 $(LOCAL_AUTH_PASS))" > /tmp/kc-local-htpasswd
	$(LOCAL_KUBECTL) -n $(LOCAL_NS) create secret generic $(LOCAL_AUTH_SECRET) \
		--from-file=auth=/tmp/kc-local-htpasswd --dry-run=client -o yaml | $(LOCAL_KUBECTL) apply -f -
	@rm -f /tmp/kc-local-htpasswd
	@echo "basic-auth secret '$(LOCAL_AUTH_SECRET)' ready (user: $(LOCAL_AUTH_USER) / pass: $(LOCAL_AUTH_PASS))"

# KEEPER=1 turns the always-on keeper on (#728), using the image
# `make keeper-build-local` put in the node. Off by default, so the ordinary
# local flow is unchanged.
local_keeper_flags = $(if $(KEEPER),--set keeper.enabled=true --set keeper.sleep.enabled=true --set keeper.image=$(LOCAL_KEEPER_IMAGE) --set keeper.imagePullPolicy=$(LOCAL_KEEPER_PULL),)

local-deploy: ## Deploy base-infrastructure + the workspace to the local cluster (KEEPER=1 for #728)
	$(LOCAL_HELM) upgrade base-infrastructure ./charts/base-infrastructure \
		--namespace $(LOCAL_NS) --set namespace=$(LOCAL_NS) --install --wait --timeout 3m
	$(LOCAL_HELM) upgrade $(LOCAL_RELEASE) ./charts/workspace \
		-f $(LOCAL_VALUES) --namespace $(LOCAL_NS) $(local_pull_flags) $(local_keeper_flags) --install --wait --timeout 5m
	# Force a rollout so a freshly `local-build`-loaded image is picked up:
	# the tag (kube-coder:local) doesn't change, so helm sees no diff and the
	# pod would otherwise keep the old image even though minikube reloaded it.
	# (apple: this restart plus local_pull_flags' Always is what re-reads it.)
	$(LOCAL_KUBECTL) -n $(LOCAL_NS) rollout restart deployment/ws-local
	$(LOCAL_KUBECTL) -n $(LOCAL_NS) rollout status deployment/ws-local --timeout=180s

local-forward: ## Port-forward the local ingress controller to localhost:8080 (blocking; Ctrl-C to stop)
	@echo "Forwarding http://$(LOCAL_HOST):8080 -> ingress-nginx. Ensure /etc/hosts maps $(LOCAL_HOST) -> 127.0.0.1 (see 'make local-info')."
	$(LOCAL_KUBECTL) -n ingress-nginx port-forward svc/ingress-nginx-controller 8080:80

local-info: ## Print local access details (/etc/hosts line, URL, credentials)
	@echo ""
	@echo "=== kube-coder local access ==="
	@echo "1. Map the host once (needs sudo):"
	@echo "     echo '127.0.0.1  $(LOCAL_HOST)' | sudo tee -a /etc/hosts"
	@echo "2. Forward the ingress (keep this running in a terminal):"
	@echo "     make local-forward$(if $(filter-out minikube,$(LOCAL_DRIVER)), LOCAL_DRIVER=$(LOCAL_DRIVER),)$(if $(filter command line,$(origin LOCAL_PROFILE)), LOCAL_PROFILE=$(LOCAL_PROFILE),)"
	@echo "3. Open:        http://$(LOCAL_HOST):8080/"
	@echo "4. Basic auth:  $(LOCAL_AUTH_USER) / $(LOCAL_AUTH_PASS)"
	@echo ""
	@echo "Logs:  $(LOCAL_KUBECTL) -n $(LOCAL_NS) logs -f deploy/ws-local -c ide"
	@echo "Shell: $(LOCAL_KUBECTL) -n $(LOCAL_NS) exec -it deploy/ws-local -c ide -- bash"

local-down: ## Remove the local workspace (add DELETE=1 to also delete the cluster)
	-$(LOCAL_HELM) uninstall $(LOCAL_RELEASE) -n $(LOCAL_NS)
	-$(LOCAL_HELM) uninstall base-infrastructure -n $(LOCAL_NS)
ifeq ($(LOCAL_DRIVER),apple)
	@if [ "$(DELETE)" = "1" ]; then $(LOCAL_APPLE) down-cluster; else echo "Cluster kept. Run 'make local-down LOCAL_DRIVER=apple DELETE=1' to delete the container cluster."; fi
else ifeq ($(LOCAL_DRIVER),kiri)
	@if [ "$(DELETE)" = "1" ]; then $(LOCAL_KIRI) down-cluster; else echo "Cluster kept. Run 'make local-down LOCAL_DRIVER=kiri DELETE=1' to delete the Kiri Kubernetes cluster."; fi
else
	@if [ "$(DELETE)" = "1" ]; then echo "Deleting minikube profile $(LOCAL_PROFILE)..."; minikube delete -p $(LOCAL_PROFILE); else echo "Cluster kept. Run 'make local-down DELETE=1' to delete the minikube profile."; fi
endif

# =============================================================================
# Try in Docker (#1040) — no Kubernetes, minikube or Helm on the host
# =============================================================================
# docker-compose.yml at the repo root; guide: docs/try-in-docker.md.
.PHONY: try try-down try-logs try-shell try-smoke

try: ## Try kube-coder in Docker: docker compose up, dashboard on http://127.0.0.1:6080 (KC_PORT)
	docker compose up -d --build --wait --wait-timeout 1800
	@echo ""
	@echo "kube-coder is up: http://127.0.0.1:$${KC_PORT:-6080}"
	@echo "  logs:  make try-logs     shell: make try-shell     stop: make try-down"

try-down: ## Stop Try in Docker (add DELETE=1 to also delete the /home/dev volume)
	docker compose down $(if $(filter 1,$(DELETE)),--volumes,)
	@if [ "$(DELETE)" != "1" ]; then echo "Volumes kept. 'make try-down DELETE=1' also deletes /home/dev (repos, memory, tasks)."; fi

try-logs: ## Follow the Try in Docker workspace logs
	docker compose logs -f workspace

try-shell: ## Open a shell in the Try in Docker workspace (as the pod user)
	docker compose exec workspace bash -l

try-smoke: ## Smoke-test Try in Docker end to end (own project + port; tears itself down)
	./scripts/try-smoke.sh
