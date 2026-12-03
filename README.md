# lucidlint — deterministic Python maintainability for agents

Lucidlint is a code maintainability gate for Python, intended to assist agents in writing highly readable, well structured code that is visibly correct and anchored in the user's domain. It sits a level up from a linter like Ruff or type checker like Pyrefly, looking at design concerns at the function or class level, rather than line by line stylistic issues.

Lucidlint packages fast deterministic auto fixes for many of its errors, reducing token spend on refactoring and rework. Agents can be quite bad at keeping track of line numbers to do repeated surgical edits - Lucidlint gets it right the first time, every time, fast and without spending tokens.

Lucidlint is highly opinionated, and produces errors for many things that human developers might consider stylistic choices. We find that human and agents alike do better work in less complex code that makes heavy use of nouns and verbs from the domain as variable, function and class names. In a codebase predominantly consumed by agents, it's reasonable and effective to be extremely strict about complexity minimisation and about separation of concerns, forcing agents to introduce more domain nouns and verbs as names in the code. This makes the code much more readable and in turn exposes bugs and makes changes less risky.

Lucidlint enforces that all rule exceptions (including exceptions for other lint or type products) have a reason provided. This allows you to check during code review that the provided reason is adequate and not covering up problems.

Lucidlint can run as an [LSP](https://microsoft.github.io/language-server-protocol/overviews/lsp/overview/), so that agents keep their work tidy as they go. It can process a single file in well under a second and an entire medium sized repo in three to four seconds.

Lucidlint is **not**:

- An LLM or AI agent. All findings and fixes are 100% deterministic.
- A style linter or type checker.

```
$ lucidlint --repo .
GATE: FAIL — 2 action(s) ... top P99 houses/app.py:149 (parse_netex_fares)
  [complexity] houses/app.py:149 — cyclomatic complexity 88 (>= 15) — fix: lucidlint fix --kind extract-method --file houses/app.py --line 149
  [swallow]    houses/app.py:210 — except that swallows — re-raise or handle it
```

---

**What it finds** — the generated rule reference is in
[RULES.md](RULES.md). 

### The agent loop, end to end

```
1. The gate (or LSP on save) reports a finding:
   [complexity] houses/app.py:149 (parse_netex_fares)
   cyclomatic complexity 88 (>= 15) — fix: lucidlint fix --kind extract-method
       --file houses/app.py --line 149

2. The agent runs the message's command — no name needed yet:
   lucidlint fix --kind extract-method --file houses/app.py --line 149

3. The tool shows the seam as a preview — what moves, its new signature,
   its first lines, and the exact command to apply:
   ...
   -    for dmep in root.iter():
   ...
   +    _extracted(dme_zone_pairs, root, zone_fares)
   # seam: line 305: for dmep in root.iter():

   Extracted (the method being created, first lines):

   def _extracted(dme_zone_pairs, root, zone_fares):
       for dmep in root.iter():
   ...
   # the name `_extracted` is a placeholder — pick a real one; apply it:
   #   lucidlint fix --kind extract-method --file houses/app.py --line 149 \
   #     --name lookup_dmep_prices

4. The agent supplies the semantic bit — the name — and applies:
   lucidlint fix --kind extract-method --file houses/app.py \
       --line 149 --name lookup_dmep_prices

5. The extraction lands: a private helper (the underscore is automatic —
   a fresh extraction has no external callers), the original function
   drops under the gate, and the next run is clean. 
```

---

## Install

**Requirements:** Python ≥ 3.12, 64-bit Linux / macOS / Windows. 

### Option 1 — the release bundle (recommended, self-contained)

Download the archive for your platform from the
[releases page](https://github.com/ashbywinch/lucidlint/releases)
(`SHA256SUMS` is published alongside for verification). Every artifact is
tested post packaging: the release pipeline installs each bundle/wheel in a
clean environment and drives `scan → fix → re-scan PASS` before upload.

```
linux x64   lucidlint-vX.Y.Z-x86_64-unknown-linux-gnu.tar.gz    (default — fixes included,
                                                                 libcst for Python 3.12–3.14)
linux musl  lucidlint-vX.Y.Z-x86_64-unknown-linux-musl.tar.gz   (static/Alpine hosts — scan only:
                                                                 the fix engine needs libcst, which
                                                                 cannot load on musl, so fixes report
                                                                 their requirement; use the wheel)
macOS arm64 lucidlint-vX.Y.Z-aarch64-apple-darwin.tar.gz
macOS x64   lucidlint-vX.Y.Z-x86_64-apple-darwin.tar.gz
Windows x64 lucidlint-vX.Y.Z-x86_64-pc-windows-msvc.tar.gz
```

```bash
tar xzf lucidlint-vX.Y.Z-<platform>.tar.gz
cd lucidlint-vX.Y.Z-<platform>/
./bin/lucidlint --version        # "lucidlint vX.Y.Z"
python3 lucidlint.py --repo .    # GATE: PASS / FAIL
```

### Option 2 — pip (the `lucidlint` command)

```bash
pip install lucidlint            # once published to PyPI
# or directly from GitHub today:
pip install "git+https://github.com/ashbywinch/lucidlint.git"
# or from a downloaded artifact (the releases page, a CI copy — the
# version in the filename is the release's own):
pip install ./lucidlint-<version>-py3-none-<platform>.whl
lucidlint --repo .
```

## Versioning

lucidlint follows [Semantic Versioning](https://semver.org/). The version
lives in FOUR places that a test pins equal — `pyproject.toml` and
`uv.lock` (the Python package), `scanner/Cargo.toml` and
`scanner/Cargo.lock` (the Rust crate); the binary and the LSP report the
version derived from them, never a hardcoded literal. The README
intentionally carries no version number so it cannot go stale.

To cut a release, classify the changes since the last tag
(`git log $(git tag --sort=-v:refname | head -1)..HEAD`):

- a breaking change (a removed/changed CLI contract, a schema-version bump,
  a behavior a caller relies on that flips) → **MAJOR** (`X`),
- a backwards-compatible feature (a new rule, fix, or option) → **MINOR** (`Y`),
- bug fixes only → **PATCH** (`Z`).

**Land everything the release contains first.** A tag is a snapshot of
`main`'s tip: merge every PR meant for this version, then bump all four
version files in one commit, tag `vX.Y.Z` on that merge commit, and push
the tag — the release workflow builds and publishes the bundles and
wheels. Tagging and then merging more work leaves the tag behind `main`
and the release missing it (v0.6.4 lagged `main` by a review-config and
lockfile fix for exactly that reason).

Verify the published artifacts, not just the workflow's success: a bundle
must report its own tag (`python3 lucidlint.py --version` → `lucidlint
X.Y.Z`, `bin/lucidlint --version` → `lucidlint vX.Y.Z`) and the sdist's
packaged version sources must agree (`pyproject.toml`,
`scanner/Cargo.toml`, `scanner/Cargo.lock` — `uv.lock` is repo-only and
is not packaged). The packaging checks assert the bundle
version and the version test asserts the four sources; both exist because
v0.6.3 shipped a bundle whose Python entry point said `0.0.0.dev`.


The pip install gives the `lucidlint` command (no `.py`, no flags with
`fix-` prefixes). 
The platform-independent sdist (`lucidlint-X.Y.Z.tar.gz`) installs anywhere, but it builds the Rust core at install time, so it needs `cargo`.

### Option 3 — as an LSP (checks what you type, on save)

The same binary is a language server. Point your editor's LSP client at:

```
lucidlint --lsp
```

The binary speaks stdio JSON-RPC and checks `.py` and `.rs` files — each
`didOpen`/`didChange`/`didSave` runs the per-file scan in process and
returns diagnostics, so you (or your agent) see findings the moment they
are created. Editor recipes (VS Code, Neovim, Emacs/eglot, Helix) are
[in this repo's docs](docs/lsp-setup.md).

### Option 4 — from a script (git hooks, CI)

The gate is a plain CLI — call it anywhere a shell runs:

```bash
# git pre-commit hook
python3 lucidlint.py --repo . --baseline lucidlint.json || exit 1
```

```yaml
# CI (GitHub Actions — the exit code is the verdict; other CI: same command)
- name: lucidlint gate
  run: python3 lucidlint.py --repo . --baseline lucidlint.json
```

`--json` emits the full action model (kind, signal, severity, file, line,
function, message, metric, churn, priority) for other tooling. `signal` is
the rule's stable identity — the name suppressions, config ignores and
baselines use — while `kind` is only the display bucket. Filter per rule on
`signal`; grouping by `kind` collapses every rule without a named bucket into
`standard` and can report a failing family as zero findings.

### First run and a baseline
```bash
lucidlint --repo .                 # see today's debt
lucidlint --repo . --update-baseline --baseline lucidlint.json   # acknowledge it
lucidlint --repo . --baseline lucidlint.json   # now fails only on NEW findings
```

Baselines lock today's debt so the gate blocks only what is new. Lucidlint will raise an error if the baseline can be lowered.

A file that holds nothing — a missing file, an empty file, `[]`, `{}` — is an empty baseline: the gate acknowledges nothing and passes. A file that holds something the gate cannot read as a baseline (invalid JSON, another JSON type, an unknown key, a count that is not a count) is a configuration error: the gate names the flaw and exits 2 instead of passing while comparing nothing.

---

## Use

### The gate

`lucidlint --repo .` prints a verdict and the prioritized findings, and
exits:

| Exit | Meaning |
|---|---|
| 0 | PASS — clean, or everything is baselined; warnings (magic numbers, broad excepts) are reported but never block |
| 1 | FAIL — new fail-severity findings, or the baseline is stale |
| 2 | usage or configuration error |

### The fix surface

Every fixable finding's message ends with the full command — copy it, run
it. The `fix` subcommand:

```
lucidlint fix --kind <family> --file <file> [--line <line>] [--name <name>] [--params a,b] [--confirm]
```

### Configuration

A `.lucidlint.toml` (or `[tool.lucidlint]` in `pyproject.toml`) silences
rules or whole groups repo-wide, with per-path overrides:

```toml
[lucidlint]
ignore = ["vague-name"]
[lucidlint."tests/**"]
ignore = ["group:architecture"]
```

Every rule is individually suppressible.

House rules: `[lucidlint.guidance]` states a repo's standing exemption
once; every matching finding's message then carries it (`— house rule: …`),
so agents read the house rule with the finding instead of pasting identical
per-site suppression whys:

```toml
[lucidlint.guidance]
magic-number = "quantities go through houses.units — never bare ints"
```

Guidance is load-bearing config — reviewed like code, keyed by exact signal
name (unknown keys are dropped).

---

## Contribute

**Repo layout**

| Path | What it is |
|---|---|
| `scanner/` | the Rust scan core: every finding family + the radon-exact CC (`radonc/`), the LSP, the CLI scan |
| `lucidlint.py` | the orchestrator: file gathering, actions, ranking, baselines, the gate verdict, the `fix` subcommand |
| `fix_engine.py` | the deterministic refactorings (libcst): extract-method, extract-class, parameter objects, renames |
| `rule_metadata.py` | the canonical rule registry — RULES.md is generated from it (`make rules`) |
| `docs/` | PRD (requirements), TECHSPEC (mechanics), PLAN (phases), the standards |

**Getting started**

```bash
make setup          # symlink hooks etc.
make test           # lint + typecheck + scanner tests + pytest
make self-check     # the tool gates itself — must be GATE: PASS
make rules          # regenerate RULES.md from rule_metadata.py
```

**Adding a finding family** — follow the checklist in
[RULES.md](RULES.md) ("Adding a finding family"): emit it in the scanner,
register it in `FAMILY_KINDS` + `RULE_GROUPS` + `rule_metadata.py`,
add the `fix:` directive, test it, and keep `make self-check` green.

**How it works** — the requirements live in [docs/PRD.md](docs/PRD.md),
the mechanics in [docs/TECHSPEC.md](docs/TECHSPEC.md), the delivery plan
in [docs/PLAN.md](docs/PLAN.md).

---

## Documentation index

- **[RULES.md](RULES.md)** — every rule, severity, language, and what it
  checks (generated from `rule_metadata.py`).
- **[docs/PRD.md](docs/PRD.md)** — the product requirements (R1–R27): why
  each capability exists.
- **[docs/TECHSPEC.md](docs/TECHSPEC.md)** — how it's built: components,
  object model, architecture, technology choices, strategic decisions.
- **[docs/PLAN.md](docs/PLAN.md)** — the delivery phases.
- **[docs/lsp-setup.md](docs/lsp-setup.md)** — editor-by-editor LSP
  configuration.
- **[docs/coding-standards.md](docs/coding-standards.md)** ·
  **[docs/testing-standards.md](docs/testing-standards.md)** ·
  **[docs/ux-standards.md](docs/ux-standards.md)** — the house standards
  the tool enforces (and the ones scaffolded into new repos).
- **[docs/writing-documentation.md](docs/writing-documentation.md)** ·
  **[docs/documentation-structure.md](docs/documentation-structure.md)** —
  the documentation standards.

## License

MIT. Issues and PRs at [github.com/ashbywinch/lucidlint](https://github.com/ashbywinch/lucidlint).

