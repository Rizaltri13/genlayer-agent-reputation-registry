# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

from genlayer import *
import json


def _epoch_seconds(iso: str) -> int:
    """Parse an ISO-8601 UTC timestamp ("YYYY-MM-DDTHH:MM:SS[.f]Z") to
    Unix epoch seconds. Manual civil-date arithmetic: deterministic and
    identical on every validator."""
    y = int(iso[0:4])
    mo = int(iso[5:7])
    d = int(iso[8:10])
    hh = int(iso[11:13])
    mm = int(iso[14:16])
    ss = int(iso[17:19])
    yy = y - (1 if mo <= 2 else 0)
    era = (yy if yy >= 0 else yy - 399) // 400
    yoe = yy - era * 400
    mp = (mo + 9) % 12
    doy = (153 * mp + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    days = era * 146097 + doe - 719468
    return days * 86400 + hh * 3600 + mm * 60 + ss


def _now() -> int:
    """Transaction time as epoch seconds. gl.message carries no
    timestamp; gl.message_raw['datetime'] is fixed for the transaction
    and therefore identical on every validator."""
    return _epoch_seconds(str(gl.message_raw["datetime"]))


def _score_band(score: int) -> int:
    """Equivalence band for a 0-10 score: 0-3 -> 0, 4-6 -> 1,
    7-8 -> 2, 9-10 -> 3. Validators agree when their scores fall in
    the same band, so one-point wobble inside a band cannot split
    consensus, while a genuinely different judgement still can."""
    if score <= 3:
        return 0
    if score <= 6:
        return 1
    if score <= 8:
        return 2
    return 3


def _tier(average_x100: int, eval_count: int) -> str:
    """Deterministic reputation tier from the on-chain aggregates."""
    if eval_count == 0:
        return "NEW"
    if average_x100 >= 800 and eval_count >= 3:
        return "TRUSTED"
    if average_x100 >= 650 and eval_count >= 2:
        return "ESTABLISHED"
    if average_x100 >= 400:
        return "EMERGING"
    return "LOW"


MAX_FETCH_FAILURES = 3
MIN_EVIDENCE_WINDOW = 60
MAX_EVIDENCE_WINDOW = 30 * 86400

STATUS_PENDING = "PENDING_EVIDENCE"
STATUS_SUBMITTED = "SUBMITTED"
STATUS_EVALUATED = "EVALUATED"
STATUS_EXPIRED_NO_EVIDENCE = "EXPIRED_NO_EVIDENCE"
STATUS_EXPIRED_UNREACHABLE = "EXPIRED_UNREACHABLE"


class AgentReputationRegistry(gl.Contract):
    """On-chain reputation for AI agents, scored by GenLayer validators.

    Agents register a public profile. A requester commissions work from
    a registered agent by publishing a title, a measurable scoring
    rubric, and an evidence window. The agent submits a public HTTPS
    evidence URL; anyone may then trigger evaluation: validators fetch
    the evidence themselves and score it 0-10 against the rubric under
    the Equivalence Principle (scores must land in the same band:
    0-3, 4-6, 7-8, 9-10). The score and a one-sentence reason are
    stored on-chain and folded into the agent's aggregate reputation
    (score_sum, eval_count, average, tier).

    Anti-gaming:
    - A requester cannot commission work from itself
      ("requester cannot create work for itself"), so an agent cannot
      inflate its own reputation with self-dealt work.
    - Scores never come from the caller: validators fetch the evidence
      and judge it; malformed verdicts fail closed (the transaction
      reverts and the work stays SUBMITTED for a retry).
    - A score must be a real integer 0-10 (booleans and out-of-range
      values are rejected), so a verdict cannot smuggle in a score
      the validators never agreed on.

    Recovery, so no work can wedge forever:
    - Evidence unreachable: a failed fetch is counted, not fatal. The
      agent may replace_evidence while SUBMITTED (the deadline does
      not move); after MAX_FETCH_FAILURES failed fetches the work
      closes as EXPIRED_UNREACHABLE with no score and no reputation
      change.
    - Agent never submits: once the evidence deadline passes, anyone
      can close_expired, ending the work as EXPIRED_NO_EVIDENCE.
      Calling it early reverts, so in-flight work is protected until
      the deadline the requester chose.
    """

    # Agent profiles (keyed by agent address).
    registered: TreeMap[Address, u256]  # 1 once registered
    agent_name: TreeMap[Address, str]
    agent_description: TreeMap[Address, str]
    score_sum: TreeMap[Address, u256]
    eval_count: TreeMap[Address, u256]
    work_count: TreeMap[Address, u256]
    # Agent enumeration for frontends (0-based index -> address).
    agent_total: u256
    agent_list: TreeMap[u256, Address]

    # Work records (keyed by work id, starting at 1).
    next_work_id: u256
    requester: TreeMap[u256, Address]
    work_agent: TreeMap[u256, Address]
    title: TreeMap[u256, str]
    rubric: TreeMap[u256, str]
    status: TreeMap[u256, str]
    evidence_url: TreeMap[u256, str]
    has_score: TreeMap[u256, u256]  # 1 once EVALUATED
    score: TreeMap[u256, u256]
    verdict_reason: TreeMap[u256, str]
    deadline: TreeMap[u256, u256]
    fetch_failures: TreeMap[u256, u256]
    evidence_replacements: TreeMap[u256, u256]

    def __init__(self):
        # TreeMap storage fields are initialized by the GenVM storage
        # layout; assigning fresh TreeMap() instances here breaks the
        # per-field type descriptors when several map types coexist.
        self.next_work_id = u256(1)
        self.agent_total = u256(0)

    # --- agent profiles -------------------------------------------------

    def _check_profile(self, name: str, description: str):
        assert 2 <= len(name.strip()) <= 60, "agent name must be 2-60 characters"
        assert len(name) <= 60, "agent name too long"
        assert 10 <= len(description.strip()) <= 500, "agent description must be 10-500 characters"
        assert len(description) <= 500, "agent description too long"

    @gl.public.write
    def register_agent(self, name: str, description: str):
        sender = gl.message.sender_address
        assert self.registered.get(sender, u256(0)) == u256(0), "agent already registered"
        self._check_profile(name, description)
        self.registered[sender] = u256(1)
        self.agent_name[sender] = name
        self.agent_description[sender] = description
        self.score_sum[sender] = u256(0)
        self.eval_count[sender] = u256(0)
        self.work_count[sender] = u256(0)
        self.agent_list[self.agent_total] = sender
        self.agent_total = self.agent_total + u256(1)

    @gl.public.write
    def update_profile(self, name: str, description: str):
        sender = gl.message.sender_address
        assert self.registered.get(sender, u256(0)) == u256(1), "agent not registered"
        self._check_profile(name, description)
        self.agent_name[sender] = name
        self.agent_description[sender] = description

    # --- work lifecycle -------------------------------------------------

    @gl.public.write
    def create_work(self, agent: Address, title: str, rubric: str,
                    evidence_window_seconds: u256) -> int:
        sender = gl.message.sender_address
        assert sender != agent, "requester cannot create work for itself"
        assert self.registered.get(agent, u256(0)) == u256(1), "agent not registered"
        assert 3 <= len(title.strip()) <= 200, "work title must be 3-200 characters"
        assert len(title) <= 200, "work title too long"
        assert 20 <= len(rubric.strip()) <= 1000, "rubric too vague to judge"
        assert len(rubric) <= 1000, "rubric too long"
        window = int(evidence_window_seconds)
        assert MIN_EVIDENCE_WINDOW <= window <= MAX_EVIDENCE_WINDOW, \
            "evidence window must be 60s to 30d"
        work_id = self.next_work_id
        self.next_work_id = work_id + u256(1)
        self.requester[work_id] = sender
        self.work_agent[work_id] = agent
        self.title[work_id] = title
        self.rubric[work_id] = rubric
        self.status[work_id] = STATUS_PENDING
        self.evidence_url[work_id] = ""
        self.has_score[work_id] = u256(0)
        self.score[work_id] = u256(0)
        self.verdict_reason[work_id] = ""
        self.deadline[work_id] = u256(_now() + window)
        self.fetch_failures[work_id] = u256(0)
        self.evidence_replacements[work_id] = u256(0)
        self.work_count[agent] = self.work_count.get(agent, u256(0)) + u256(1)
        return int(work_id)

    @gl.public.write
    def submit_evidence(self, work_id: u256, url: str):
        assert self.status.get(work_id, "") == STATUS_PENDING, "work not awaiting evidence"
        assert gl.message.sender_address == self.work_agent[work_id], \
            "only the commissioned agent can submit evidence"
        assert _now() <= int(self.deadline[work_id]), "evidence deadline passed"
        assert url.startswith("https://"), "evidence must be a public https URL"
        assert len(url) <= 500, "evidence URL too long"
        self.evidence_url[work_id] = url
        self.status[work_id] = STATUS_SUBMITTED

    @gl.public.write
    def replace_evidence(self, work_id: u256, new_url: str):
        """The commissioned agent may swap in a working evidence URL
        while the work is SUBMITTED (e.g. the first URL turned out to
        be unreachable). The evidence deadline does not move, so
        replacement cannot stall the requester indefinitely; the
        fetch-failure counter resets for the new URL."""
        assert self.status.get(work_id, "") == STATUS_SUBMITTED, \
            "only submitted work can replace evidence"
        assert gl.message.sender_address == self.work_agent[work_id], \
            "only the commissioned agent can replace evidence"
        assert new_url.startswith("https://"), "evidence must be a public https URL"
        assert len(new_url) <= 500, "evidence URL too long"
        self.evidence_url[work_id] = new_url
        self.fetch_failures[work_id] = u256(0)
        self.evidence_replacements[work_id] = (
            self.evidence_replacements.get(work_id, u256(0)) + u256(1)
        )
        self.verdict_reason[work_id] = "Evidence URL replaced by agent; awaiting evaluation."

    @gl.public.write
    def evaluate(self, work_id: u256):
        assert self.status.get(work_id, "") == STATUS_SUBMITTED, "no evidence to evaluate"
        rubric = self.rubric[work_id]
        url = self.evidence_url[work_id]

        def judge() -> str:
            try:
                resp = gl.nondet.web.get(url)
                http_status = int(getattr(resp, "status", 200))
                page = resp.body.decode("utf-8", errors="ignore")
            except Exception:
                return json.dumps({
                    "fetch_failed": True, "score": 0,
                    "reason": "Evidence fetch failed (network error).",
                })
            if http_status != 200 or len(page.strip()) == 0:
                return json.dumps({
                    "fetch_failed": True, "score": 0,
                    "reason": f"Evidence fetch failed (HTTP {http_status}).",
                })
            task = (
                "You are scoring an AI agent's work against a public rubric, "
                "using only the evidence page below.\n"
                f"Rubric: {rubric}\n"
                f"Evidence page ({url}):\n{page[:6000]}\n"
                'Answer with JSON only: {"score": <integer 0-10>, '
                '"reason": "<one sentence>"}'
            )
            raw = gl.nondet.exec_prompt(task, response_format="json")
            verdict = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(verdict, dict):
                return json.dumps({
                    "fetch_failed": False, "score": 0,
                    "reason": "Judge returned a malformed verdict.",
                    "malformed": True,
                })
            verdict["fetch_failed"] = False
            return json.dumps(verdict)

        raw = gl.eq_principle.prompt_comparative(
            judge,
            principle=(
                "Two answers are equivalent only if their 'fetch_failed' "
                "booleans are identical and either both are malformed or "
                "their integer 'score' values fall in the same band: "
                "0-3, 4-6, 7-8, or 9-10. The 'reason' wording may differ."
            ),
        )
        verdict = json.loads(raw) if isinstance(raw, str) else raw
        assert isinstance(verdict, dict), "validator verdict must be an object"
        fetch_failed = verdict.get("fetch_failed")
        assert isinstance(fetch_failed, bool), "validator verdict fetch_failed must be boolean"
        if fetch_failed:
            failures = int(self.fetch_failures.get(work_id, u256(0))) + 1
            self.fetch_failures[work_id] = u256(failures)
            if failures >= MAX_FETCH_FAILURES:
                self.status[work_id] = STATUS_EXPIRED_UNREACHABLE
                self.verdict_reason[work_id] = (
                    f"Evidence unreachable after {MAX_FETCH_FAILURES} fetch attempts; "
                    "work closed without a score."
                )
            else:
                self.verdict_reason[work_id] = (
                    f"Evidence fetch failed (attempt {failures}/{MAX_FETCH_FAILURES}); "
                    "agent may replace the evidence URL."
                )
            return
        assert not verdict.get("malformed"), "validator verdict was malformed"
        score_value = verdict.get("score")
        assert isinstance(score_value, int) and not isinstance(score_value, bool), \
            "validator verdict score must be an integer"
        assert 0 <= score_value <= 10, "validator verdict score out of range"
        agent = self.work_agent[work_id]
        self.score[work_id] = u256(score_value)
        self.has_score[work_id] = u256(1)
        self.verdict_reason[work_id] = str(verdict.get("reason", ""))[:280]
        self.status[work_id] = STATUS_EVALUATED
        self.score_sum[agent] = self.score_sum.get(agent, u256(0)) + u256(score_value)
        self.eval_count[agent] = self.eval_count.get(agent, u256(0)) + u256(1)

    @gl.public.write
    def close_expired(self, work_id: u256):
        """Anyone may close work whose evidence deadline passed with
        no submission, so a vanished agent cannot leave the record
        pending forever. Calling it before the deadline reverts."""
        assert self.status.get(work_id, "") == STATUS_PENDING, \
            "only work awaiting evidence can expire"
        assert _now() > int(self.deadline[work_id]), "evidence deadline not reached yet"
        self.status[work_id] = STATUS_EXPIRED_NO_EVIDENCE
        self.verdict_reason[work_id] = (
            "Evidence deadline passed without a submission; work expired."
        )

    # --- views ----------------------------------------------------------

    @gl.public.view
    def get_agent(self, who: Address) -> dict:
        total = int(self.score_sum.get(who, u256(0)))
        count = int(self.eval_count.get(who, u256(0)))
        average_x100 = (total * 100) // count if count > 0 else 0
        return {
            "address": str(who),
            "registered": self.registered.get(who, u256(0)) == u256(1),
            "name": self.agent_name.get(who, ""),
            "description": self.agent_description.get(who, ""),
            "score_sum": total,
            "eval_count": count,
            "average_x100": average_x100,
            "tier": _tier(average_x100, count),
            "work_count": int(self.work_count.get(who, u256(0))),
        }

    @gl.public.view
    def agent_count(self) -> int:
        return int(self.agent_total)

    @gl.public.view
    def get_agent_by_index(self, index: u256) -> dict:
        assert int(index) < int(self.agent_total), "agent index out of range"
        return self.get_agent(self.agent_list[index])

    @gl.public.view
    def get_work(self, work_id: u256) -> dict:
        scored = self.has_score.get(work_id, u256(0)) == u256(1)
        return {
            "id": int(work_id),
            "requester": str(self.requester.get(work_id, Address(b"\x00" * 20))),
            "agent": str(self.work_agent.get(work_id, Address(b"\x00" * 20))),
            "title": self.title.get(work_id, ""),
            "rubric": self.rubric.get(work_id, ""),
            "status": self.status.get(work_id, "NONE"),
            "evidence_url": self.evidence_url.get(work_id, ""),
            "scored": scored,
            "score": int(self.score.get(work_id, u256(0))) if scored else -1,
            "verdict_reason": self.verdict_reason.get(work_id, ""),
            "deadline": int(self.deadline.get(work_id, u256(0))),
            "fetch_failures": int(self.fetch_failures.get(work_id, u256(0))),
            "evidence_replacements": int(self.evidence_replacements.get(work_id, u256(0))),
        }

    @gl.public.view
    def registry_size(self) -> int:
        return int(self.next_work_id) - 1
