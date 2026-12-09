# lucidlint rule reference

Lucid means a reader who has never seen this code — a human or an agent — can
understand it and change it safely without first reading the rest of the
repository. Judge lucidity with common sense and the wider software
community's established practice for clear design: separation of concerns,
effective encapsulation, code that is obviously correct, and anti-fragility —
every change leaves the code safer to change again, not merely passing today's
tests. Name things with the domain's own nouns and verbs so the code connects
to what the reader already knows. When a case is not covered by these rules,
search for the current best practice and weigh it against them and the code in
front of you; do not apply a practice the code does not support. Metrics are
proxies for these qualities, never the goals themselves.

Every rule below exists for one reason: code that is maintainable, lucid,
and obviously correct. A finding is a pointer, not a verdict — its message
and suggested fix state the reasoning and exist to make the reader reflect.
Judge each with common sense: what is the best way to make this code more
maintainable, lucid, and obviously correct? When the suggested fix isn't the
optimal class design for maintainability, draw on your knowledge of good
class design to devise a better one. Suppress only where the finding itself
does not apply — and give the why a reviewer can check.

Every finding is one of two severities:

| Severity | Meaning |
|---|---|
| **fail** | Blocks the gate (`GATE: FAIL`) unless baselined |
| **warn** | Reported but never blocks the gate — fix if you want, but the gate passes |

## Suppression

Any finding can be silenced with a `lucidlint: ignore` comment on its line
or within a few lines above it (a 3-line window — one decorator or stacked
comment may intervene), provided you write a *reason*:

```python
# lucidlint: ignore magic-number the gate threshold — this literal is the defined limit
MAX_RETRIES = 3
```

A suppression without a why is itself a finding. Every `# type: ignore` /
`#[allow(...)]` / `#[ignore]` follows the same rule — the gate checks that a
reason accompanies it. A suppression naming a FAMILY also covers its variant
kinds (`ignore latent-class <why>` exempts `closures`, `partition`, and
`strewing` findings — the family collapse is `final_kind`'s, mirrored by
`FAMILY_VARIANTS` in common.rs).

A multi-line suppression comment must put its `lucidlint: ignore` marker on
the **last** line, within the window above the code; a marker farther up
never matches and is reported stale.

## Adding a finding family

Every finding has two identifiers — don't conflate them:

- **`signal`** — the raw family kind (e.g. `magic-number`). This is what
  suppressions match on: `lucidlint: ignore <signal> <why>`, config
  `ignore = ["<signal>"]`, `group:<name>` membership, and baseline
  identity.
- **`kind`** — the display kind in reports, `final_kind`'s output. Families
  without a named bucket collapse to `standard` (the message explains the
  rule).

A new family is registered in **one place**: a `Rule` in
`rule_metadata.py`'s `CATALOG` (kind, severity, config/display group,
languages, description, the display bucket — `None` for the kind's own
bucket, `"standard"` to collapse, or a family name shared with its
variants). Then:

1. Emit the finding in the scanner (`finding("<kind>", "<severity>", ...)`
   or the rustscan `finding` helper) — the drift gate fails if the catalog
   entry has no emission or the severities disagree, so the emission is the
   one thing that lives with the rule logic, not the metadata.
2. Run `make rules` — it regenerates RULES.md AND
   `scanner/src/rules_gen.rs` (FAMILY_KINDS, STANDARD_KINDS,
   FAMILY_VARIANTS, `final_kind`, `rule_groups`), and the Python
   `RULE_GROUPS` derives from the same catalog at import. Every derived
   artifact shares the catalog as its source — there is no second
   registration point to forget (this is the review-log B6 lesson: the
   family/variant map was a hand-maintained second list and `strewing`
   drifted out of it).

If the family has a fix (mechanical or structural), the finding MESSAGE
ends with the machine-parseable directive `— fix: <kind> [--name <N>]`;
the output layer rewrites it into the FULL command
(`lucidlint fix --kind <kind> --file <file> --line <line> [--name <N>]`)
so the agent is told the exact invocation (R27).

Then: unit tests for the scanner path, an orchestrator test if the family
changes gate behavior, a suppression test (`lucidlint: ignore` + config
`ignore`), and `make self-check` — the tool scans its own repo, so the
house code must be clean under the new family (or the finding baselined
with a why).

<!-- RULES-GENERATED:START -->

## Group 1: Architecture & design

&dagger; *More likely to conflict with existing conventions. The threshold values (15 CC, 120 lines, 5 fields, 0.9 dice) are opinionated — adjust by suppressing specific findings with a why.*
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **complexity** | fail | Both | Cyclomatic complexity ≥ 15 (radon-equivalent rules: `if`/`elif` count, `match` arms minus wildcard, `&&`/`||`, ternary, loops, `assert!`, closures +0 walked) — Extract Function: `lucidlint fix --kind extract-method --file <F> --line <L>` previews the best self-contained seam (placeholder name — the extracted function is private by construction, so the fix underscores it); apply with `--name <N>` (the name IS the commitment — no `--confirm`). |
| **long-param-list** | fail | Both | A function with > 5 parameters (receiver/`self` excluded) — introduce a parameter object. A decorated function that no production code references is a framework entry point: the registrar builds the call and binds each parameter by name (a Typer command's `--help` IS the signature), so there is no call site to shorten and no parameter object to introduce. A decorated function the repo calls (an `@lru_cache`d builder, a `@classmethod`) keeps the finding. Python resolves the decorated case repo-wide; the undecorated signature and the Rust arm are judged from the signature alone. |
| **large-function** | fail | Both | Function spans ≥ 120 lines — the steps it performs are not named, so a reader cannot hold the whole job: extract each domain step into a named function. |
| **several-definitions** | **warn** | Both | A module holding 3–10 top-level definitions — Python functions and classes (constants are data); Rust types, groups of functions that take one type (a class equivalent), and functions left with no receiver. A module holds one concern, and a concern is a class (in Rust, a type with its impl). The message writes both cases: if the definitions are one concern, they become that class's fields and methods; if they are several, the module is split until each concern has its module and its class. A decorated function is a framework entry point, not a definition the module owns; a module-level `__getattr__`/`__dir__` hook is a protocol hook, not a definition; a private module function (`_name`) is the module's own helper, and its privacy is enforced by `private-code-leakage`. The upper rung is `many-definitions`. |
| **many-definitions** | **warn** | Both | A module holding more than 10 top-level definitions — Python public functions and classes (a private module function is the module's own helper, and a module hook is not a concept, so neither is counted); Rust types, groups of functions that take one type (a class equivalent), and functions left with no receiver. Past ten, the module is a grab bag of concerns: split it by concern, one module per concern, each holding the class it is about. The second rung of the `several-definitions` ladder, in both languages. |
| **closures → latent-class** | fail | Both | A function defining ≥2 inner functions/closures (≥15 CC *or* ≥60 line span) — the nested structure is a class waiting to be extracted. |
| **partition → latent-class** | fail | Python | The field-partition variant of latent-class: a class's methods partition its state (each group touches a disjoint subset) — the class is really that many independent classes. A field is a name bound on self, and a method's state includes what the methods it calls (own, or inherited from a direct base) use; a call is not a field, and a constructor is the class's wiring, not a connector. |
| **strewing → latent-class** | fail | Both | ≥3 free functions sharing the same leading parameter — they share data, so the class exists without its methods: in Python, extract the class (or the struct that already names it); in Rust, give the struct an impl and move the functions onto it. |
| **misplaced-method → latent-class** | fail | Python | A module-level function called from a method with `self.<attr>` arguments matching every parameter — the class already holds the data, so the function is that class's method in exile; move it onto the class. |
| **derived-method → latent-class** | **warn** | Python | A module-level function whose only parameter is a class this module defines, and whose body reads that parameter's fields and returns one value. If the function is likely to change alongside changes to the class, and unlikely to change alongside changes to the module that holds it, it should be a member of the class. A warning, because the tool cannot know which. |
| **assembly-class → latent-class** | fail | Python | A function assembles >=3 structures by threading the same data through module-level functions whose outputs feed each other's inputs — a class in waiting: the threaded state belongs on an object, the module functions are its methods. |
| **tuple-record → latent-class** | fail | Python | A dict whose values are same-arity tuples read with constant integer indexes — an anonymous record; make it a class (the record's fields are the tuple positions). |
| **wide-tuple → latent-class** | fail | Python | A tuple annotation with 3+ fixed elements (parameter, return, or variable) — an anonymous record: the positions carry meaning the call site cannot see. 2-tuples are pairs; tuple[X, ...] is a variadic sequence, not a record. 4+ elements fail, 3 warns. |
| **data-clump → latent-class** | fail | Python | >=3 module functions sharing the same parameter pair — the pair travels together, so it is a data clump. Two directions: give the clump its own class named with a domain noun (a subset of a larger record may legitimately be its own value), or — when an existing class's fields already account for the clump (exact names, or derived properties like `scale.unit`) — make the functions methods of that class. |
| **shared-path → latent-class** | **warn** | Python | The same path expression — a shared run of names and path-shaped literals — built in >=2 production modules. The run is one value with no home: name the class when the functions share a leading parameter pair, or give it one constant/module home when they do not. |
| **duplicate-expression** | **warn** | Python | The same non-trivial expression — 15+ nodes and two or more meaningful steps, with key literals abstracted — occurs more than once in production Python (any files, any functions). It is one idea with no name: make one helper, predicate, or type alias. |
| **shared-construction** | **warn** | Python | The same constructor call — the same class, the same builtin conversion of its raw arguments — at more than one site. The type has a name; the conversion does not. Add one named constructor to the class (for example `from_values`) and call it at every site. This is the small-call gap below `duplicate-expression`'s node floor; that rule owns the larger shapes. |
| **feature-envy → latent-class** | fail | Python | A method reads another object's fields more than its own state — the logic belongs on that object (feature envy); move the computation onto the envied class as a method. A module-level function that takes only one parameter, a class the repo defines, and reads its fields four or more times is the same shape; the repo-wide pass resolves the class, so a `Path` or `Request` is not named as a home. |
| **undeclared-attribute** | fail | Python | A class must DECLARE its members — annotated in the class body, in __slots__, or in __init__ — not assign them quietly in member functions. A plain `self.x = ...` in __init__ or any member assigned outside the constructor without a declaration is a finding: declare it. |
| **sibling-value-class** | **warn** | Python | Two classes in one package over the same data — >=2 shared instance fields and >=2 structurally equivalent accessors reading only those fields, with no containment or inheritance: one of them is the duplicate; keep one class and move the other's extra accessors onto it. |
| **duplicate-field → latent-class** | fail | Python | A class and a class it CONTAINS both hold the same >=2 fields — duplicated domain state across a containment edge; one source of truth should own it. |
| **module-cohesion** | fail | Graph | A file whose nodes split across ≥2 graph communities (each ≥2 nodes) holds several sub-domains — split the module at the domain seams. |
| **record-shape** | fail | Both | A signature, a literal, or a module-level annotated constant leaves a record unnamed: a bare dict/grab-bag, a dict of records, a fixed-size tuple (including a 2-tuple pair), or a list of records, plus a dict literal with constant keys. Type the shape as a class; a map whose values are the class that names them still asks for the collection class, except a parameter the function only reads: its content is already named, and no operation belongs to the collection. |
| **detached-method** | **warn** | Both | A method that never touches its receiver — a classmethod should always use `cls`; a plain method should use `self` or move out — it doesn't use instance state; make it a `@staticmethod`/associated fn or move it out of the class. |
| **duplicate** | **warn** | Both | Dice similarity ≥ 0.9 (structural skeleton bigrams) over the same data (the body's string literals and attribute names) — copy-paste; extract the shared logic. The same data with different declared types is one algorithm with two contracts: give it one base. A pair whose data differs does different work and is not reported. |
| **mixed-module** | **warn** | Rust | A Rust module whose top-level definitions fall into parts that never reference each other, by one of two arms: ≥ 3 groups of items that reference each other (each group is a connected component of the item graph, so one group is one concept however many items it holds), or a module of ≥ 20 definitions whose items fall into ≥ 6 disconnected parts (several small groups plus stand-alone items — the grab bag no single family size reveals). Impl blocks belong to their type, `use`/`mod` are boundaries rather than items, and test items are skipped. Move each group into its own module, named after what its members are about. |
| **duplicate-module** | fail | Both | Two modules or classes with the same structural skeleton (>= 0.9 Dice) and the same declared fields — plus, for two classes, identical constants — a structural match: a fix can land in one copy and miss the other; reconcile the copies into one. A copy generated from the other and pinned by a check that fails when they diverge is not a fork; the finding does not apply. |
| **static-husk** | **warn** | Python | A class with no state of its own (no `self.X =` anywhere, no dataclass fields, no properties) whose members are all staticmethods — a namespace wearing a domain noun: it presents an object's shape while owning nothing. |
| **delegating-husk** | **warn** | Python | A class where every instance method's body is exactly `return F(<all params>)` with F a module-level function — an indirection layer with no behavior; callers could reach the functions directly (dissolve the husk — never inline). |
| **process-class** | fail | Python | A top-level class whose name is a process noun (Builder, Validator, Importer, ...) — a verb wearing a noun: the work belongs on the domain objects it operates on; the four-part honesty test decides (fold, rename, or delete). |
| **forwarding-chain** | fail | Python | A method whose body exactly forwards to a module function that forwards to another class's method (depth >= 2) — dead indirection inside an already-coupled module; collapse the chain (never when the chain is the only coupling between two otherwise-independent modules — then it is a deliberate boundary). |
| **closure-cluster → latent-class** | **warn** | Python | A method whose nested closures partition its locals — a class-in-a-method; the split is structurally visible but often a deliberate cohesive serving method, so a warning, not a demand. |
| **layer-mix** | fail | Graph | A file calls into multiple architectural layers (determined via the code-review-graph contract) — files belong in one layer. |
| **folder-mix** | fail | Graph | Files in a directory are split across graph communities — they belong together. |
| **flat-folder** | **warn** | Both | A directory holding 20+ browsable files (source modules and docs, combined) — a folder that large stops telling a reader which files belong together; split it into coherent domain subsets, one subfolder per thing its members are about, never by file kind, size or number. |
| **scattered-instance → latent-class** | **warn** | Python | ≥2 module-level bindings that construct a class defined in this repo — one object holds them, and the class that uses it owns it. A single registry or container object is exempt. |

## Group 2: Style & correctness
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **code-in-literal** | **warn** | Both | A string literal holds a code block (line-start `fn`/`def`/`class`/`let`/`impl`/`use`/`import`/`for`/`if`/`match`, several lines) or a snippet passed to a scan/compile/exec helper — the code has no file, so no linter or test runs it. Move it to a real file under `tests/fixtures/` and read the file. |
| **magic-number** | **warn** | Both | Numeric literal (outside 0/1/2) used as an operand — name it as a constant. |
| **debug-artifact** | fail | Both | `dbg!()` / `.unwrap()` / `.expect()` in production Rust; `breakpoint()` in production Python — debugging left in. |
| **noop-statement** | fail | Both | Expression statement that discards its value (`x;`, `a + b;`) — dead statement. |
| **unreachable** | fail | Both | Statement after an unconditional `return`/`break`/`continue`/`panic!` — dead code is deleted. |
| **vague-name** | fail | Both | Type ending in Manager, Handler, Store, Repository, Controller, Utils, or Info with significant size/methods — the domain concept should name it. |
| **class-module** | fail | Python | A Python module whose public class(es) aren't findable by name: exactly one class whose name doesn't match the filename, or >=2 public classes where any name doesn't match the stem — rename the file to match, or split the module so every public class lives in a file named after it. Exception: a declarations-only Protocol/ABC the module's namesake class satisfies (the DI seam exists because that class does, and it belongs beside it). |
| **builtin-shadow** | fail | Python | A variable/parameter that shadows a Python builtin (`list`, `dict`, `str`, `id`...). |
| **broad-except** | **warn** | Python | `except Exception`/`BaseException` — catch the exceptions the handler handles; a boundary catch states its blast radius in the suppression's why. |
| **boolean-arg** | fail | Both | A boolean literal passed as a call argument (`connect(host, True)`) — name the flag at the call site. |
| **positional-literals** | **warn** | Both | A call passing ≥2 literals of the same kind positionally (`set_limits(10, 20)`) — a swapped argument is a silent bug; use keyword arguments. |
| **swallow** | fail | Both | A catch that neither re-raises nor exits with control flow (no return/break/continue); in Rust, a `Result`/`Option` discarded with `let _ =` — the error vanishes, re-raise or handle it. |
| **inline-import** | fail | Python | `import` inside a function body (Python) — imports belong at module top. |
| **private-code-leakage** | fail | Python | A private name reached from another module: importing an underscore symbol (`from m import _x`), importing a private module path (`import pkg._internal`), or reading a private attribute on an imported name (`m._x`). A private name belongs to the module that defines it; reach a public API, or move the call into that module. Making it public is not the default fix: once a name is public, other code can depend on it and it has to keep working. Before making it public, check whether the class mixes concerns and the function belongs on the class that owns them, or the caller is doing work the callee should own. A package's `__init__.py` may reassemble names from its own package; a peer module may not, and another package's private name is leakage even in a facade. |
| **global-state** | fail | Both | Any module-level variable assignment — mutable or constant, mutated or not: values are a class's private internals. The finding names the action for the value's kind — mutable container, constant, or re-binding. Exception: global services containers and framework-required globals (`app = Flask(...)`, DI registries). |
| **unused** | **warn** | Python | A function or class defined in production code that's never referenced anywhere in the repo (same-file references count — Python only). |
| **duplicate-def** | fail | Both | A module-scope def/class/import that shadows an earlier module-scope binding of the same name — the later definition wins legally, but it is a shadowing hazard (dispatch or edit mistake); rename one. |
| **restating-docstring** | **warn** | Both | A docstring whose content words all appear in the body's own tokens — it restates the code; name the concept instead. |
| **displaced-docstring** | **warn** | Python | A module, class or function whose body opens with something other than a string while a bare string sits below the first statement — Python only reads a docstring from the first statement, so the words are discarded and `__doc__` is None while the source still reads as documented. If the string states the owner's contract, move it to the first line; if it documents the member above it, add the owner's own docstring above that member. A string after `self.<field> = ...` documents that field (the attribute-docstring form), so it is not a displaced docstring. |
| **duplicate-block** | **warn** | Both | An identical statement block (≥3 statements) appearing twice in one function — duplicated work. Byte-identical copies: delete one. The same statements with a different type or value: the finding names the varying type or value — consider parameterising the type, or taking the value as a parameter — or reconcile the two if they have diverged. |
| **import-cycle** | fail | Both | Circular imports — restructure modules. |
| **docs-link** | fail | Both | An internal MD link or backticked path does not resolve to an existing file. |
| **docs-undiscoverable** | fail | Both | A doc file is not reachable from `AGENTS.md` (the repo's doc index) via the link graph. |

## Group 3: Test discipline
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **monkeypatch** | fail | Python | `monkeypatch`/`unittest.mock.patch` — prefer dependency injection. |
| **third-party-patch** | **warn** | Python | A test patches a global in a third-party module (`@patch("sdk.Client.run")`, `monkeypatch.setattr("sdk...", ...)`). No object fake can be injected without changing the dependency; if it has a seam, use it, otherwise keep the patch and record why the boundary is the test's subject. Patching a module the repo owns stays `monkeypatch` (fail). |
| **skipif** | fail | Both | `@pytest.mark.skipif` on environment presence (`os.environ`, `sys.platform`, etc.), a bare `@pytest.mark.skip`, or `#[test] #[ignore]` — a skipped test rots; fake the dependency instead. |
| **fakefs** | fail | Both | Real filesystem I/O (`open`, `pathlib.Path`) in a test without `pyfakefs` — tests fake the filesystem. |
| **no-assert-test** | fail | Both | A test function with no assertion anywhere in its body — it can never fail. |
| **test-asserts-source** | **warn** | Both | A test asserts on code text — a code-shaped fragment, a code block, or a name holding one — instead of on what the code actually does. A text match pins one spelling, so it passes even when the code does nothing. Keep the test: assert what the code actually does instead; do not delete or weaken the test to silence this. |

## Group 4: Suppression discipline
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **suppression** | fail | Both | `lucidlint: ignore <signal>` with no explanation — every exemption needs a why. |
| **type-ignore** | fail | Python | `# type: ignore` with no comment — a suppression is itself a finding; explain why the checker is wrong. |
| **allow-reason** | fail | Rust | `#[allow(...)]` / `#[expect(...)]` with no reason comment on the line or the line above. |
| **noqa** | fail | Python | `# noqa` / `# pragma: no cover` with no explanation — a suppression is itself a finding. |
| **stale-suppression** | fail | Both | A `lucidlint: ignore` / `ignore-file` that no longer suppresses anything — remove it. |
| **bulk-suppression** | **warn** | Both | One signal suppressed at 10+ sites: repeated identical whys are a policy decision (a config guidance or documented config ignore), not per-site judgment - mass suppression hides systematic problems from review. |

## Group 4.5: Refactoring advice

&dagger; *(all warn) These detect the code SHAPE a Fowler refactoring targets. Auto-fixes exist for the Python loop family (`loop-pipeline`/`loop-sequence` rewrite the loop(s) into comprehensions — the Rust shapes are detection-only, the message names the combinator), magic-number, vague-name, and long-param-list; the rest are named in the message for the agent to hand-apply.*
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **guard-clauses** | **warn** | Python | ≥3 levels of if-in-if ("arrow code") — Replace Nested Conditional with Guard Clauses: invert to early returns. |
| **latent-visitor** | **warn** | Both | ≥2 operations dispatching over the same element family (`isinstance`/`type()` chains) — Replace Conditional with Visitor: elements accept a visitor with `visit_<Type>` methods. Chains this rule claims are exempt from conditional-polymorphism — one ruling per chain. |
| **conditional-polymorphism** | **warn** | Python | An if/elif chain of ≥4 arms dispatching on the same value — Replace Conditional with Polymorphism. |
| **special-case** | **warn** | Python | ≥3 repeated `None`/empty checks on one name — Introduce Special Case. |
| **unnamed-condition** | **warn** | Both | A condition joining ≥3 facts about one name, or about several, with no name for the decision — name it as a predicate and call it. Exempt: a function whose body is exactly `return <condition>` (the name already exists), and a condition about `self` alone (internal state on an object that already has a name). |
| **unnamed-classification** | **warn** | Both | A match or if/elif chain of ≥3 cases sorting one value into constants, with no name for the classification — name the cases as one kind and return it. Exempt: the chain is the function's whole body (the function's name is the name). |
| **middle-man** | **warn** | Python | A method that only forwards (`return self.x.y(...)`) — Remove Middle Man. Exempt where the advice cannot be taken: the delegated member is not declared anywhere in the scanned codebase (a library's method — the wrapper is where that library meets our interface); the method is an operator the language invokes (`__add__`, `__len__`), so no call site exists to take the advice; the method is a member of an `ABC`/`Protocol` declared in the class's own module, or of one the class names as a base, whose parameters it accepts (the class's own contract — an interface in an unrelated module is not evidence about this class); or the call fixes an argument the target defaults (`self.dump(by_alias=True)`) — the policy lives in the named method. |
| **unused-setter** | **warn** | Python | A `set_*` method or property setter never referenced — Remove Setting Method. |
| **loop-pipeline** | **warn** | Both | A loop whose body is only a collection mutation (Python: append/add/update, `name += [..]`, or a subscript store; Rust: `acc.push(item)` or `acc[i] = v`, plain or behind one if-filter) — Replace Loop with Pipeline: a comprehension (Python) or a combinator (Rust: `.map(..).collect()` when the loop creates the collection (over the indices for an `acc[i] = v` store), `.filter(..)` for the guarded write, `.extend(..)` when the loop only pushes onto a collection that already held items). Python: the target must be the loop's own fresh collection (not a parameter, an earlier binding, or the loop's own iteration variable), and the loop must not read it in its iterable — that is a traversal (a `while` drain, or no loop at all), not a comprehension — nor in the item it appends, its if-guard, or a store's index or value (a running ordinal, a prior element, a guard on its length): that is a scan over growing state, and no comprehension carries it. A `for ... else` is not a comprehension either. |
| **mutating-loop → loop-pipeline** | **warn** | Both | A loop that mutates >=2 pieces of state that survive it (Python: accumulated collections, rebound names, object writes; Rust: rebinds/compound-assigns of fn-scope locals, mutating receiver calls including a chained receiver, and a `&mut name` argument) — the changes are invisible at the call site; Replace Loop with Pipeline: compute each output from the input instead. Exempt: a traversal — a condition that removes from a name its body writes (`while let Some(x) = work.pop()`), or a cursor over a collection the body grows (`while i < work.len()`) — its writes are the walk's state, not outputs. |
| **loop-sequence → loop-pipeline** | **warn** | Both | A statement list with >=2 sequential (non-nested) loops — loops in sibling if/else/match branches never run together and are separate groups — each is a pass that changes the function's state; combine the passes or extract each loop into a named step (a pipeline of comprehensions / combinators when the loops share or feed state). |
| **loop-hoist → loop-pipeline** | **warn** | Both | A loop that mutates exactly one surviving name but whose body is > a couple of statements — the body computes more than it adds; hoist the per-item step into a named helper that returns the value, then combine or fold. Exempt: a traversal (a worklist drain or a cursor over a collection the body grows) — it has no per-item value to fold. |

## Group 5: Hotspot & risk

`high-risk` and `over-abstraction` require the optional `code-review-graph` tool (installed separately or via `pip install code-review-graph`); `hotspot` uses git churn plus the scan's own CC, and `churn-untested` uses git churn plus the repo's coverage snapshot. Each rule degrades silently when its input is absent.
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **high-risk** | fail | Graph | A function with >10 callers, no test coverage, and/or a security-related name (`auth`, `login`, `token`, `sql`...). |
| **hotspot** | fail | Both | A file in the top N% by churn with a function at ≥15 CC — volatile code that needs refactoring. |
| **churn-untested** | fail | Both | A code file in the top N% by churn that the repo's coverage snapshot names with no covered line — volatile and unverified. A file the snapshot does not name is UNKNOWN, never flagged; a snapshot older than the repo's tests reports verify as a warning. |
| **over-abstraction** | fail | Graph | An abstract base class (Python ABC) with exactly one concrete subclass — the abstraction doesn't earn its keep. |

## Group 6: Cross-cutting
| Rule | Severity | Language | What it checks |
|---|---|---|---|
| **standard** | — | — | Catch-all for findings that don't fit the named families above. The finding's message explains what's wrong. |

<!-- RULES-GENERATED:END -->

## The `--include-tests` flag

By default, test files (`tests/`, `test_`-prefixed, `#[cfg(test)]` items in Rust) are scanned for Group 3 rules and the test-quality signals only — their magic numbers, complexity, and architecture findings are suppressed (tests have different standards). Pass `--include-tests` to scan everything in test files.

`--test-quality` is the gate's explicit test run: it includes test files but judges them by the test-quality signals (`test-asserts-source`, `code-in-literal`) instead of production standards. It implies `--include-tests`. `make self-check` uses both flags, so the gate sees tests without applying production standards to them.