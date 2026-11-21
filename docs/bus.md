# aura-maintainer on the Aura bus (#1, aura#5128)

Repo modifications go through the **target workspace's** bus: one
worldline per cycle, the fixture/patch evidence on the channels, and
KEEP/ROLLBACK under the coordinator's constraint gate — the same
worldline and audit perf's hypotheses and harness's verdicts live on.
Enabled by `AM_BUS_WORKSPACE=N`. Without it every bus call is a no-op and
a run is byte-identical (older Aura builds have no `std/bus`).

## Two faces, one contract

- **Hold mode** (`agent/maintainer.aura` + `agent/bus.aura`): the cycle
  process attaches as role 3 (maintainer), caps `read|publish|trial|keep|
  rollback` = 31 — the maintainer *accepts* constraints, it does not write
  them. The worldline opens with the trial (`mutate:rebind`), the fixture
  score is published as metric `940000 + cycle` plus a patch record naming
  the rebind's node, and the verdict is `bus:keep` (value = trial score)
  or `bus:rollback`. KEEP runs the coordinator's current constraint set
  **before** the live install; a rejection restores the champion and
  downgrades the cycle to `ROLLBACK` with reason `bus-constraint-rejected`
  — no local bypass. The audit row is the single exit: anything not KEEP
  rolls the worldline back, then detaches.
- **Repo mode** (`harness/repo_run.py` + `harness/bus.py` +
  `harness/bus_peer.aura`): the cycle loop stays Python and still spawns
  no Aura *cycle* process; one bus peer process serves the whole run
  (JSON lines: trial / patch / keep / rollback / audit / quit). The
  worldline opens before the worktree apply; the patch evidence is metric
  `950000 + cycle` = the after-file sha prefix (a legal immediate) plus a
  patch record. KEEP goes through `bus:keep` **before** the audit row is
  fsynced; a rejection restores the worktree and records
  `bus-constraint-rejected`. Every failure path rolls the worldline back.

## Exit semantics

`close()`/finish withdraws any pending trial and detaches. A crash or EOF
is a disconnect: the coordinator rolls back the session's pending trials
and reclaims its loans (the delivered semantics) — an orphaned worldline
never outlives the run, and the committed evidence and audit stay for the
next tool. The host keeps serving after detach (single-peer sequential
service; simultaneous multi-peer is aura#5377).

## No local shortcut

There is no force-keep flag. When the bus is enabled, a KEEP that the
coordinator's constraints reject is downgraded to ROLLBACK in both modes;
the Python re-gate (`commit_record`) only ever sees the agent's decision,
so a bus rejection cannot be resurrected. Proposal bodies cannot reach
the bus: `bus:` is in the agent's deny list.

## Tests

`harness/test_bus.py` (needs `AURA_BIN` with `std/bus` + `bus:host` and
the target submodule; skipped otherwise): a repo KEEP lands on the bus
and a harness-shaped reader sees the same audit and metric; an expert's
`allow-small` constraint downgrades the KEEP to `bus-constraint-rejected`
and the human tree stays untouched; bus-off is identical.

## Primitive surface note

The agent uses the post-v0.2.1 spellings (`query :find-define`,
`query :defines`, `mutate :snapshot`, `mutate :restore`); the retired
`workspace:`/`ast:` aliases were unregistered in aura c58f7afa3.
