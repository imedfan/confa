PYTHON ?= $(shell command -v /opt/homebrew/bin/python3.12 || command -v python3.12 || command -v python3.11 || command -v python3)
VENV := .venv
VENV_PYTHON := $(VENV)/bin/python
VENV_PIP := $(VENV)/bin/pip
VENV_RUFF := $(VENV)/bin/ruff
VENV_STAMP := $(VENV)/.installed

.PHONY: install run test-one build

$(VENV_STAMP): requirements.txt requirements-dev.txt
	@test -n "$(PYTHON)" || (echo "Python 3.11+ not found"; echo "BUILD FAILURE"; exit 1)
	@$(PYTHON) -c 'import sys; assert sys.version_info >= (3, 11), f"Need Python 3.11+, got {sys.version}"' || (echo "BUILD FAILURE"; exit 1)
	@test -x "$(VENV_PYTHON)" || "$(PYTHON)" -m venv "$(VENV)"
	"$(VENV_PIP)" install -r requirements.txt -r requirements-dev.txt
	@touch "$(VENV_STAMP)"

install: $(VENV_STAMP)

run: $(VENV_STAMP)
	"$(VENV_PYTHON)" -m agent_room $(ARGS)

test-one: $(VENV_STAMP)
	@if [ -z "$(T)" ]; then \
		echo "Usage: make test-one T=test_module[,test_module#test_name]"; \
		echo "BUILD FAILURE"; \
		exit 1; \
	fi
	@if "$(VENV_PYTHON)" -c 'import glob, os, subprocess, sys; \
raw = sys.argv[1]; \
tokens = [tok for part in raw.split(",") for tok in part.split() if tok]; \
args = []; \
[args.extend(["::".join([m, *rp]) if rp else m for m in (sorted(glob.glob(mod)) or [mod])]) \
 for tok in tokens \
 for mod_raw, rp in [(tok.split("::", 1)[0], tok.split("::", 1)[1].split("::")) if "::" in tok else ((tok.split("#", 1)[0], tok.split("#", 1)[1].replace("#", "::").replace(".", "::").split("::")) if "#" in tok else (tok, []))] \
 for mod in [(mod_raw if "/" in mod_raw else os.path.join("tests", mod_raw)) + ("" if mod_raw.endswith(".py") else ".py")]]; \
sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-v", *args]))' "$(T)"; then \
		echo "BUILD SUCCESS"; \
	else \
		echo "BUILD FAILURE"; \
		exit 1; \
	fi

build: $(VENV_STAMP)
	@if "$(VENV_RUFF)" check . && "$(VENV_PYTHON)" -m pytest -v; then \
		echo "BUILD SUCCESS"; \
	else \
		echo "BUILD FAILURE"; \
		exit 1; \
	fi
