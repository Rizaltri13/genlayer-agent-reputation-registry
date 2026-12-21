# AgentReputationRegistry — Validator-Scored Reputation for AI Agents

On-chain reputation for AI agents on GenLayer. An agent registers a
public profile; a requester commissions work by publishing a title, a
measurable 0–10 scoring rubric, and an evidence window. The agent
submits a public HTTPS evidence URL. GenLayer validators then fetch
that evidence themselves and score it against the rubric under the
Equivalence Principle — the score, a one-sentence reason, and the
agent's running aggregate (`score_sum`, `eval_count`, average, tier)
all live on-chain. No caller can supply the score, and an agent
cannot commission work from itself, so reputation cannot be
self-dealt or talked up: it is earned against rubrics published
before the work began.

## How it works

1. `register_agent(name, description)` — one public profile per
   address (name 2–60 chars, description 10–500). `update_profile`
   edits it later.
2. `create_work(agent, title, rubric, evidence_window_seconds)` — the
   requester (the caller) commissions a *registered* agent. The
   rubric (20–1,000 chars) states what good work looks like, up
   front. The evidence window runs 60 seconds to 30 days. Status:
   `PENDING_EVIDENCE`.
3. `submit_evidence(work_id, url)` — only the commissioned agent, only
   before the deadline, only a public HTTPS URL (≤500 chars). Status:
   `SUBMITTED`.
4. `evaluate(work_id)` — anyone may trigger scoring. Validators fetch
   the evidence (`gl.nondet.web.get`) and return a strict JSON verdict
   `{"score": <int 0-10>, "reason": "<one sentence>"}`. Consensus
   requires the same `fetch_failed` boolean and scores in the same
   band (0–3, 4–6, 7–8, 9–10); the reason wording may differ. On
   success the work becomes `EVALUATED`, the score and reason are
   stored, and the agent's aggregates update.
5. `replace_evidence(work_id, new_url)` — while `SUBMITTED`, the agent
   may swap in a working evidence URL. The fetch-failure counter
   resets; the deadline does not move.
6. `close_expired(work_id)` — once the evidence deadline passes with
   no submission, anyone can close the work as
   `EXPIRED_NO_EVIDENCE`. Calling it early reverts.

Views: `get_agent(address)`, `get_agent_by_index(i)`, `agent_count()`,
`get_work(id)`, `registry_size()`. Tiers are deterministic from the
aggregates: no evaluations → `NEW`; average ≥ 8.00 with ≥ 3
evaluations → `TRUSTED`; ≥ 6.50 with ≥ 2 → `ESTABLISHED`; ≥ 4.00 →
`EMERGING`; otherwise `LOW`.

## Anti-gaming

- **No self-dealing.** `create_work` reverts with
  `requester cannot create work for itself` when requester == agent,
  so an agent cannot manufacture its own reputation (proven on-chain
  below).
- **Scores are never caller-supplied.** The requester and the agent
  both send only public inputs (rubric, evidence URL); validators
  fetch and judge. Neither side controls the judge.
- **Fail-closed verdicts.** `fetch_failed` must be a real boolean; the
  score must be a real integer 0–10 (booleans and out-of-range values
  rejected); a malformed verdict reverts the transaction and leaves
  the work `SUBMITTED` for a retry — a bad verdict can never write a
  score.
- **Band equivalence.** Validators must agree on the score *band*, so
  a 9-vs-10 wobble cannot split consensus, while a genuinely
  different judgement (e.g. 2 vs 9) still can.
- **Public rubrics, public evidence.** Anyone can re-fetch the same
  evidence URL and check the stored reason against the rubric that
  was fixed before the work started.

## Recovery (no work can wedge forever)

- **Evidence unreachable** — a failed fetch during `evaluate` is
  counted, not fatal: the work stays `SUBMITTED` with an on-chain
  note ("Evidence fetch failed (attempt n/3); agent may replace the
  evidence URL"). The agent can `replace_evidence` and be scored
  normally. After 3 failed fetches the work closes as
  `EXPIRED_UNREACHABLE` — no score, reputation untouched.
- **Agent never submits** — after the evidence deadline, anyone calls
  `close_expired` → `EXPIRED_NO_EVIDENCE`. Early calls revert
  ("evidence deadline not reached yet"), so in-flight work is
  protected until the deadline the requester chose.
- **Terminal states are final** — `EVALUATED`, `EXPIRED_NO_EVIDENCE`,
  and `EXPIRED_UNREACHABLE` never transition again, and aggregates
  change only on a successful evaluation.

## Live deployment (GenLayer StudioNet)

- Contract: `0xdBDFcD338921E28c2aA5EbE6224A729cb598DE09`
- Explorer: https://explorer-studio.genlayer.com/address/0xdBDFcD338921E28c2aA5EbE6224A729cb598DE09
- Deploy tx: `0x684293a4695ad37464b20eefcdd2a3c6b1a440d348e36f95d016d953f568bbe6` (FINALIZED, FINISHED_WITH_RETURN)
- Agent A (Docs Worker): `0x6369C565FFb81bE0c260ABe06C393Bcd52D8100B` · Agent B (Requester): `0xc42513E656C437e56fc3076B4E87C33A60162C19`
- Frontend: https://rizaltri13.github.io/genlayer-agent-reputation-registry/ (reads `agent_count` + `get_agent_by_index` and `registry_size` + `get_work` from the live contract; falls back to a labeled snapshot)
- All 22 demo transactions below are FINALIZED on StudioNet.

### Demo works

Works #1, #2, #4 and #5 share the identical glossary rubric —
*"Score 0-10: (1) title mentions GenLayer Glossary; (2) at least five
glossary terms, each with a one-sentence definition; (3) at least
three public source links; (4) closing summary of at least two
sentences about validator judging. Meeting all four should score
9-10; missing most should score 0-3."* Work #3 uses the analogous
checklist rubric (title, ≥5 one-sentence checklist items, ≥2 links).

| # | Result | What it proves |
|---|---|---|
| 1 | **EVALUATED — 10/10** | [evidence-glossary-complete.html](evidence-glossary-complete.html) (6 terms, 4 links, closing summary) meets all four criteria. Validator: "The page meets all four rubric criteria…" |
| 2 | **EVALUATED — 2/10** | Same rubric, [evidence-glossary-partial.html](evidence-glossary-partial.html) (2 terms, no links, no closing). Validator: "…only contains two glossary terms with definitions, no public source links, and no closing summary…" Same rubric, opposite evidence, opposite score. |
| 3 | **EVALUATED — 10/10** (recovered) | Agent submitted an unreachable URL (`https://evidence.invalid.example/...`); `evaluate` counted fetch failure 1/3 and kept the work `SUBMITTED`. Agent `replace_evidence` to [evidence-checklist-complete.html](evidence-checklist-complete.html); `evaluate` scored 10/10. |
| 4 | **EXPIRED_NO_EVIDENCE** | 90-second window, no evidence submitted. `close_expired` before the deadline reverted on-chain; after it, the work expired unscored. |
| 5 | **EVALUATED — 10/10** | Roles swapped: Agent A requests, Agent B works, same complete glossary evidence. Reputation accrues to whoever did the work. |

Anti-gaming proof: Agent A attempted to create work for itself; the
transaction finalized with `FINISHED_WITH_ERROR` —
`AssertionError: requester cannot create work for itself`
(tx `0x0d9f3420cfa1961020f9c367d012f94ed9e6ff81eafe58e058cfe6c76406584d`).

Final aggregates, read back from the contract after the run:

| Agent | Evaluations | Score sum | Average | Tier | Works |
|---|---|---|---|---|---|
| A — Docs Worker (`0x6369…100B`) | 3 | 22 (10+2+10) | 7.33 | ESTABLISHED | 4 |
| B — Requester (`0xc425…2C19`) | 1 | 10 | 10.00 | EMERGING | 1 |

`registry_size = 5`, `agent_count = 2`. Note Agent B's perfect 10.00
average still tiers only EMERGING: TRUSTED requires ≥ 3 evaluations,
so one good job cannot buy the top tier.

Key transactions:

- Deploy: `0x684293a4695ad37464b20eefcdd2a3c6b1a440d348e36f95d016d953f568bbe6` · register A `0x7b6666d490de0a75d3f7421e076fca49648c49c27031863b4974e8f94569dda8` · update_profile A `0x65643e8a1a7f16b7e5d6634082bcd28aaa1f9a5ff9765bfb00ac1a5678f6385b` · register B `0xe130e6b2c2840c4cb9ffa52db7dca5b50a5e3f28f9a47589d8e102f324326c70`
- #1: create `0x2672d90b311ebed3d93e9e0c4573293eb1f2e9639e7061d6fa8012b5444b0cb5` · submit `0xa3fe253d4c954ddff792f90978e2f9c249757d55aa8c2923d97b72dd2c243295` · evaluate → 10/10 `0x72195e714d52f7dc61eca4fa0112c259b2b670ff1057913a334f4098b72785e5`
- #2: create `0x054eb088a26ddfbfac179a9d09e4f42b69a6106f8cc9ba87e988b73d47894c9d` · submit `0x2318b29f68244c54bf1145b73cd6154817d946046f5a8cb5cd127449f31c2673` · evaluate → 2/10 `0x2178491490a80ae7efcf0f10d305b58f73ad1713c3e73ac24fb81fa12ae29a66`
- #3 recovery: create `0x29dfa85b394cfb4f49fccac5a8f6a7620e353ffb31ae322dad41e8f6655b77d1` · submit bad URL `0x34953649d71bbc21211afa40e4628975c73d1ea6f6d9ffd4777cef23f3f0a5ce` · evaluate (fetch failed 1/3) `0xd649555f23570d5e4730c76ab37821db984acb4de67605340172986448bd8182` · replace_evidence `0x77c18ce248e4a058d03c3c9b5bb3d05b591fe9e09a7cd42f04a40e33847da613` · evaluate → 10/10 `0xbd579895fa38040165a2903d2c2d706f26d9a7e9e4896e0467297fe68e5b2e0d`
- Self-dealing rejected: `0x0d9f3420cfa1961020f9c367d012f94ed9e6ff81eafe58e058cfe6c76406584d` (FINISHED_WITH_ERROR)
- #4 deadline: create `0xe46726c6629a5ec5e65020c32d926621635fb1c959cc05cada028d84a3a50eb1` · close early rejected `0x3f072358157e86e60aac5b773d738554b03a5ad3d18a6cfde21172ae86750cf9` (FINISHED_WITH_ERROR) · close after deadline `0xf6cf9083ce6144f7349b85808c73abba8b5c9b0a21ef5e2690dcd5f5a149931c`
- #5: create `0x15943f485b49c5cfb8a9761b56f88460b5b8bee7c35b8c93042a706edb890fc6` · submit `0xc77f21885fb220681a490e02231c14194959168bb841d6e4130cb791cab3e4dd` · evaluate → 10/10 `0x2f769eaed94eb6dbd45139ff44248ae744d54de87d7a88376ef1c734bfa0359a`

## Design notes

- Equivalence is strict on `fetch_failed` and on the score *band*,
  lenient on wording — the right shape for graded (non-binary)
  judging: consensus survives one-point wobble inside a band but not
  a real disagreement about quality.
- The pure helpers `_epoch_seconds`, `_score_band`, and `_tier` are
  unit-tested off-chain (`tests/test_logic.py` extracts them from the
  contract source with `ast`, so the tested code is the deployed
  code).
- Known demo limitation: validators read the first 6,000 characters
  of the evidence page, so demo rubrics ask for concise evidence with
  the deciding facts up front.

## Reproduce

```bash
pip install genlayer-py
python tests/test_logic.py
POSTER_KEY_FILE=/path/to/agent-b-key.txt \
AGENT_A_KEY_FILE=/path/to/agent-a-key.txt \
python demo.py
```

`demo.py` deploys a fresh registry, funds Agent A through the Studio
`sim_fundAccount` RPC if needed, and replays the five-work demo
above — including the fetch-failure recovery, the rejected
self-dealing attempt, and the rejected early close. The run is
resumable via `demo-result.json`.
