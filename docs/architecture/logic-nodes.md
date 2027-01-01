# Logic node architecture

How the built-in Logic function blocks are structured, which dependencies are allowed between
them, and how to add a new block. Applies to everything below `obs/logic/`.

## Why

Every built-in function block used to be declared in one central list in `obs/logic/node_types.py`.
Unrelated blocks — boolean operators, timers, notifications, HTTP integration — shared one file, so
a one-line change to a single block produced a diff (and a review) in the context of the complete
catalogue, and every parallel branch touching any block conflicted with every other one.

The catalogue is now assembled from one module per function block. A change to a block touches that
module and its tests; shared infrastructure is only touched when the shared contract itself changes.

## Layout

```text
obs/logic/
├── alarm_ack.py             # state machine called by the alarm_ack dispatcher branch
├── booleans.py              # to_bool: the boolean rule shared by executor and engine modules
├── capabilities.py          # authorization capability identifiers per node type
├── executor.py              # shared execution dispatcher (see "Execution")
├── graph_analysis.py        # shared graph/topology helpers
├── hems_surplus.py          # control engine called by the hems_surplus dispatcher branch
├── manager.py               # scheduling, persistence, runtime
├── math_rules.py            # rule list and used inputs of the math_rules block
├── models.py                # NodeTypeDef, NodeTypePort, FlowData, …
├── registry.py              # assembles the catalogue, lookup helpers
├── validation.py            # persistence-time validation shared by API and manager
├── node_types.py            # deprecated compatibility facade → registry.py
└── nodes/
    ├── __init__.py          # docstring only — no imports, no side effects
    ├── base.py              # helpers shared by node modules (port())
    ├── logic/               # one package per node category …
    │   ├── __init__.py      # category registry: NODE_TYPES
    │   ├── and_node.py      # one module per function block: NODE_TYPE
    │   ├── …
    ├── datapoint/
    ├── hems/
    ├── math/
    ├── string/
    ├── timer/
    ├── astro/
    ├── notification/
    ├── integration/
    ├── script/
    └── ai/
```

All of these rules are enforced by the guardrail tests in
`tests/unit/logic/test_node_architecture.py`; uniqueness, the category match and the classification
rule additionally raise from `obs/logic/registry.py` at import time:

- **The package name is the category.** A module in `obs/logic/nodes/timer/` must declare
  `category="timer"`. The set of packages equals the set of keys in `BUILTIN_NODE_CATEGORIES`.
- **One function block per module**, exported as exactly one module-level `NODE_TYPE`.
- **Every node module is registered** in the `NODE_TYPES` tuple of its category package.
- **Category `__init__.py` files are registration only** — imports, the `NODE_TYPES` tuple and
  `__all__`. No functions, no classes, no business logic.
- **Dependency direction.** Node modules, category packages and `nodes/base.py` may import
  `obs.logic.models`, `obs.logic.nodes.base` and unrelated shared helpers, but never
  `obs.api.*`, `obs.logic.manager`, `obs.logic.executor` or `obs.logic.registry`. The dependency
  always points *towards* the node, never out of it.
- **`nodes/base.py` must not import a concrete node module** — it is the shared bottom layer. It is
  also the only place for helpers shared between blocks: every other module inside a category
  package must be a function block, and categories stay flat (no nested sub-packages).
- **`registry.py` only combines category registries.** It imports category packages, never single
  node modules, and defines nothing beyond the catalogue assembly and the lookup helpers.
- **Node type identifiers are unique** and every registered type is either implemented in the
  dispatcher or listed as intentionally non-executing.
- **No node classifies itself.** `has_external_side_effect` / `required_capability` come from
  `obs/logic/capabilities.py` via the registry; a node module setting them fails on import.
- **Every registered category is rendered by the palette** — the category ids in
  `gui/src/components/logic/NodePalette.vue` and the registered categories must match, otherwise a
  block would be registered but invisible in the editor.

`obs/logic/nodes/__init__.py` deliberately has no import side effects, so a single node module can
be imported — and reviewed — without pulling in the rest of the catalogue.

## Contract of a function block

A node module declares the complete node-specific contract: metadata, ports, configuration schema
and defaults.

```python
"""Node definition for the ``clamp`` function block (Begrenzer)."""

from __future__ import annotations

from obs.logic.models import NodeTypeDef
from obs.logic.nodes.base import port

NODE_TYPE = NodeTypeDef(
    type="clamp",  # stable public identifier — persisted in graphs
    label="Begrenzer",
    category="math",  # must equal the package name
    description="Begrenzt den Eingangswert auf [Min, Max].",
    inputs=[port("value", "Wert")],
    outputs=[port("result", "Ergebnis")],
    config_schema={
        "min": {"type": "number", "default": 0, "label": "Minimum"},
        "max": {"type": "number", "default": 100, "label": "Maximum"},
    },
    color="#7c3aed",
)
```

`type` is a **persisted public identifier**: saved graphs, exports and the logic editor address
blocks by it. Renaming or removing one is a breaking change; unknown types are replaced by a
`missing_node` placeholder on import.

The module file name drops the redundant category prefix (`math_map` → `math/scale.py`,
`timer_delay` → `timer/delay.py`, `string_concat` → `string/concat.py`); blocks whose identifier
carries no prefix keep it (`clamp`, `random_value`, `wake_on_lan`). Python keywords need a suffix:
`and` → `logic/and_node.py`.

`has_external_side_effect` and `required_capability` must **not** be set in the node module — the
registry rejects a self-classified node on import. Classification is derived centrally from
`obs/logic/capabilities.py` when the catalogue is assembled, so a node that is listed neither in
`LOGIC_NODE_CAPABILITIES` nor in `PURE_LOGIC_NODE_TYPES` stays unclassified and is denied by the
Logic run preflight until it has been reviewed. Without that rule a new node module could declare
`has_external_side_effect=False` and be executed as a pure block without ever passing that review.

## Registry

`obs/logic/registry.py` combines the per-category tuples into the public catalogue:

```python
BUILTIN_NODE_CATEGORIES  # {category: (NodeTypeDef, …)} — catalogue order
BUILTIN_NODE_TYPES  # flat, classified catalogue (order is API-visible)
NODE_TYPE_REGISTRY  # {type: NodeTypeDef}
get_node_type(type_)  # single lookup, None when unknown
list_node_types()  # complete catalogue, served by GET /api/v1/logic/node-types
```

Registration is **explicit** — imports, no runtime package scanning: deterministic, checkable by a
type checker, and a duplicate or misplaced registration raises on import instead of silently
changing the catalogue.

The catalogue order is grouped by category and follows the palette order in
`gui/src/components/logic/NodePalette.vue`. The palette regroups by category itself, so this order
only decides the sequence inside a category.

`obs/logic/node_types.py` remains as a **deprecated compatibility facade** that re-exports
`BUILTIN_NODE_TYPES`, `NODE_TYPE_REGISTRY`, `get_node_type` and `list_node_types`, so branches
developed in parallel keep working. New code imports from `obs.logic.registry`.

`get_node_type()` and `list_node_types()` are also the intended merge point for dynamically
discovered (non-built-in) node types: such a lookup extends these two functions in `registry.py`
and nothing else.

## Execution

Node *behaviour* lives in exactly two **explicitly documented shared handlers**:

| Handler | Responsibility |
|---|---|
| `GraphExecutor._eval_node` (`obs/logic/executor.py`) | per-tick evaluation: `case "<type>":` branch per block |
| `LogicManager` (`obs/logic/manager.py`) | orchestration around a tick: scheduling, DataPoint wiring, async side effects, persisted block state |

Node-specific *execution* branches anywhere else are not allowed — they belong either in the node's
own module or in one of these two handlers. A few shared modules legitimately key on node types for
non-execution concerns; those are listed below and are the complete set.

Extracting per-node executors out of the dispatcher is a separate, behaviour-preserving step and
intentionally not part of the structural split (see issue
[#1109](https://github.com/open-bridge-project/openbridgeserver/issues/1109), migration step 6). When it
happens, a node module gains its own `execute()` and the registry maps `type → executor`; the node
contract above is designed to absorb that without moving files again.

Dispatcher coverage is enforced: every registered node type must have a `case` branch, and a branch
for an unregistered type fails the guardrail test. The `LogicManager` branches are documented, not
test-enforced.

Two registered types are intentionally never executed and fall through the dispatcher's `case _`
no-op branch: `comment` (purely visual annotation) and `ai_logic` (placeholder). They are listed as
`NON_EXECUTING_NODE_TYPES` in the guardrail test; every other registered type must have a branch.

A block whose algorithm is too large for a `case` branch (`hems_surplus`, `alarm_ack`) keeps the branch a
thin call into a pure, I/O-free engine module next to the executor (`obs/logic/hems_surplus.py`,
`obs/logic/alarm_ack.py`): it
reads neither the clock nor the graph — `now` and the per-node state dict are passed in — so the
dispatcher remains the only place that decides *when* a node runs.

### Node-specific knowledge outside node modules

Besides the two handlers above, these shared modules still key on individual node types. This is the
complete set — when a new block needs handling in one of them, extend the existing structure there
and update this table, rather than opening a node-specific branch somewhere new:

| Location | Node-specific knowledge | Why it is not (yet) in the node module |
|---|---|---|
| `obs/logic/validation.py` — `_DURATION_FIELDS`, `MISSING_NODE_TYPE` | duration bounds for `timer_delay`, `timer_pulse`, `api_client` and the output interval of `countdown`; `validate_node_types` (#1517) rejects a type outside the catalogue on create and update, lets the `missing_node` import placeholder through and tolerates a type the stored graph already contains | persistence-time validation runs before execution; a per-node validation hook on the node contract is the intended replacement. `missing_node` is the placeholder for a type that has no node module |
| `obs/logic/graph_analysis.py` — `TICK_BOUNDARY_NODE_TYPES` (mirrored in `LogicView.vue`), `TIMER_NODE_TYPES` | `memory`, `timer_delay` and `timer_pulse` are tick boundaries: their output does not depend on their inputs within a run, so a feedback loop through one is no cycle (the manager reads a timer's trigger level after the run); `TIMER_NODE_TYPES` are the blocks whose timing the `LogicManager` owns | a graph-topology property, evaluated without instantiating nodes |
| `obs/logic/graph_analysis.py` — `_TYPE_EXTRA_CONFIG_KEYS`, `_TYPE_EXTRA_CONFIG_KEY_PATTERNS`, `_heating_legacy_warnings` | `data` keys outside a type's `config_schema` that `POST /graphs/validate` must not report as `unknown_config_field`: per-port negation on `and`/`or`/`xor`/`binary_stats`, `string_concat.text_<n>`, `datapoint_read`/`datapoint_write.value_map`, the migrated `api_client` secret-file names, and `heating_circuit`'s legacy thresholds (reported as `ignored_config_field` where the runtime skips them) | keys the editor or a read-time migration writes without declaring them in `config_schema`; a block that starts writing such a key must be added here, or `/graphs/validate` reports it |
| `obs/logic/math_rules.py` — `edges_in_use`, used wherever `GraphExecutor`, `LogicManager` and `analyze_topology` follow edges to decide what a value affects (edge map, effective edges, event freshness, trigger levels, cycles; mirrored in the GUI by `mathRulesEdgesInUse`); the wiring signature of a timer trigger deliberately keeps all edges, because the rule text is a setting | an edge into a `math_rules` input that no rule uses is ignored for the run, so a missing or failed value there holds back neither the block nor a Change Filter behind it; the pulse check `_fresh_fan_in_preserves_output` plays every joint state of the pulse origins upstream through the stateless blocks it reaches (`_math_rules_ignore_pulses`) | which inputs count depends on the configured expressions, not on the port definition. Accepted limit: a block behind a `math_rules` block without a result computes on with its missing-input default, as behind any other block, and an `alarm_ack` cannot tell that value from a real one; passing absence on is a matter for the whole engine (#1660), not for this block. The help recommends the direct connection |
| `obs/api/v1/logic.py` | `comment` excluded from layout-only diffs (as is the cosmetic `data.label` block name of every node); `datapoint_read`/`datapoint_write` for usage reporting; `missing_node` placeholder on import, and its shape canonicalized on read (pre-#1157 generated label marker dropped, a missing type carried in `label` promoted to `original_type`); the read-time migrations of stored `node.data` keys (`_migrate_legacy_node_data` in `obs/logic/manager.py`: the `api_client` secret-file names and, #1377, a `timer_delay`/`timer_pulse` duration stored under the sibling block's key) applied on read, in the layout-only comparison and before `POST /graphs/validate` — the manager applies them when it loads a sheet, and its `_TIMER_DURATION_KEYS` is also the key `_timer_duration` reads | API-level concerns (change detection, usage lists, import fallback, read-time migrations) |

Note that `_DURATION_FIELDS` duplicates bounds the node definitions already declare in their
`config_schema` (`min`). Deriving them generically would silently widen validation to every
config field carrying a `min` (for example `input_count`) and reject graphs that are accepted
today, so it is deliberately left as an explicit table.

## Adding a new function block

1. **Create the node module** `obs/logic/nodes/<category>/<block>.py` with a single `NODE_TYPE`.
   Use an existing category package; only create a new one when the block genuinely belongs to a
   new category (then also add it to `CATEGORY_IDS` in `NodePalette.vue` and to
   `BUILTIN_NODE_CATEGORIES`).
2. **Register it** in the `NODE_TYPES` tuple of the category's `__init__.py` — the only catalogue
   file a new block touches. `registry.py` stays untouched.
3. **Classify it** in `obs/logic/capabilities.py`: either add it to `LOGIC_NODE_CAPABILITIES` with
   its capability (for blocks with external side effects) or to `PURE_LOGIC_NODE_TYPES`. Without
   this the block cannot be executed.
4. **Implement it** as a `case "<type>":` branch in `GraphExecutor._eval_node`, unless the block is
   purely visual. Two consequences to think through for a block that carries state across runs or
   deliberately withholds an output:
   - *Withholding a handle.* Omitting a key from the returned dict means "sent nothing", which is
     not the same as returning `None`: a downstream Memory retains its value, a Change Filter does
     not pulse, and a Write Object does not write. Register the handle in
     `retained_boundary_handles` (`GraphExecutor.execute`) and `init_retained_boundary_handles`
     (`LogicManager.initialize_graph`) so the deliberate absence is not reported as a failed
     upstream producer on every run. `hems_surplus` takes the other route for *level* outputs that
     are merely unchanged: its dispatcher branch returns every level output at its current value
     plus `_emitted`, the handles actually sent this tick. Downstream logic always computes with
     the level; a directly wired Write Object without its own trigger is marked `_skip_unchanged`,
     gets the last value even of a trigger output between firings (that edge counts as a level in
     `_hems_level_edge`) and is written only when it differs from its `last_write_val`; with the
     block's "only on change" off it gets a value only when `_emitted`. Action-node freshness
     (`_event_fresh_inputs`) honours `_emitted`. Its *trigger* outputs are events: present
     only on the run that sent them, a firing being the run that sent True, and traced as pulse origins (`_PULSE_ORIGIN_NODE_TYPES`,
     `_hems_trigger_handles`) like Edge Detection's. In `GraphExecutor.execute` an absent trigger
     output or a removed consumer's handle is a boundary; an absent *level* (or any handle of a
     failed block) is a failed producer. `initialize_graph` excludes the block and treats every
     wired handle of it as a boundary. A run made obsolete by a save undoes its ticks of the block
     (`run_tag`, `undo_hems_run`).
   - *Save/startup state.* `LogicManager.initialize_graph` evaluates the sheet on a **throwaway**
     state copy, so a block whose output depends on persisted state needs a decision. Listing it in
     `_INIT_EXCLUDED_NODE_TYPES` (as `memory` and `statistics` are) keeps it out of the pass
     entirely — but then it also gets no baseline, and for an edge-triggered block that means the
     first real transition is swallowed. The alternative, which `change_filter` and `edge_detect`
     use, is to take part in the pass, commit the seeded state via `_INIT_STATE_ALWAYS_COMMIT`, and
     add the block's outputs to `changed_targets` so no write descends from it — a save is not an
     event. Choosing neither publishes a write derived from state that is then discarded, and the
     same write fires again on the next real execution.
   - *Discrete pulses.* A trigger output that fires per event, not per level, must be listed in
     `_discrete_pulse_handles` in `LogicManager`, or two consecutive pulses reaching a host_check /
     wake_on_lan look like one sustained trigger and the second is deduplicated away.
   - *`None` is "nothing arrived".* An unseeded Read Object emits `None`, and on an event-driven
     run `LogicManager` neutralizes a Change Filter's no-pulse placeholder to `None` on unrelated
     branches (issue #1090). A block that accumulates state must treat that as "did not happen"
     rather than coercing it to `0`/`False` — see hysteresis' `if val is None` and statistics'
     `if val is not None` — and register its value handle in the `stateful_data_handle` table plus
     `_stateful_relay_correction_ids` so the manager's correction pass reaches it.
5. **Add focused tests** in `tests/unit/logic/nodes/<category>/test_<block>.py`, mirroring the
   source layout, plus execution tests for the dispatcher branch.
6. Frontend, translations and the block table in `README.md` / `README.de.md` follow the normal GUI
   and i18n rules.
7. **Write its help section and declare its id** — add `## <Label> {#<help-id>}` to
   `help/{de,en}/logic/blocks-<category>.md` and set the matching `help_id="…"` on the node type
   definition. `NodePalette.vue` renders a help button from that declared value, and
   `tools/check_help_contract.py` fails CI when a palette-visible block declares no id or points at a
   section that does not exist. A block without `help_id` gets no button rather than a dead one.

Beyond the capability classification (step 3) and the dispatcher branch (step 4) — both of which are
part of implementing the block, not of defining the catalogue — no shared file is involved: the
catalogue contract tests pick up a new block automatically. `PUBLISHED_NODE_TYPES` in
`tests/unit/logic/test_node_registry.py` only needs an edit when an identifier is deliberately
**removed** — that is the breaking direction.

## Tests

| Scope | Location |
|---|---|
| One function block (metadata, defaults, ports) | `tests/unit/logic/nodes/<category>/test_<block>.py` |
| Catalogue contract (uniqueness, classification, API, compatibility) | `tests/unit/logic/test_node_registry.py` |
| Architectural guardrails (layout, dependency direction, dispatcher coverage) | `tests/unit/logic/test_node_architecture.py` |
| Cross-cutting validation on the API/persistence boundary | `tests/unit/test_logic_node_type_defaults.py` |
| Execution behaviour | `tests/unit/test_logic_*.py`, `tests/integration/test_logic_*.py` |
