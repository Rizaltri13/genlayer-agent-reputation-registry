"""Reproduce the AgentReputationRegistry StudioNet demo end to end.

Deploys a fresh AgentReputationRegistry and runs five works:
  #1 EVALUATED (high)  - complete glossary evidence vs the glossary rubric
  #2 EVALUATED (low)   - same rubric, partial glossary evidence
  #3 EVALUATED (high)  - recovery: unreachable evidence URL counts one
                         fetch failure, agent replace_evidence()s the
                         complete checklist page, evaluation succeeds
  #4 EXPIRED_NO_EVIDENCE - 90-second evidence window: close_expired
                         before the deadline reverts; after it, the
                         work expires unscored
  #5 EVALUATED         - roles swapped: Agent A requests, Agent B works
Plus a rejected self-dealing attempt (an agent creating work for
itself reverts on-chain). Final reads verify both agents' aggregates.

Requirements: pip install genlayer-py. Set POSTER_KEY_FILE to a file
containing a StudioNet private key with test GEN (Agent B / requester)
and AGENT_A_KEY_FILE to the second agent's key file. Agent A is funded
through the Studio sim_fundAccount RPC if needed. Evidence pages are
the public files in this repository. The run is resumable: progress is
kept in demo-result.json (override with DEMO_OUT).
"""
import json, os, time, datetime
from genlayer_py import create_client, create_account, studionet
from genlayer_py.types.calldata import CalldataAddress

AGENT_B_KEY = os.environ["POSTER_KEY_FILE"]
AGENT_A_KEY = os.environ["AGENT_A_KEY_FILE"]
HERE = os.path.dirname(os.path.abspath(__file__))
CODE_PATH = os.path.join(HERE, "agent_reputation_registry.py")
OUT_PATH = os.environ.get("DEMO_OUT", os.path.join(HERE, "demo-result.json"))
RAW = "https://raw.githubusercontent.com/Rizaltri13/genlayer-agent-reputation-registry/main"
EVIDENCE_GLOSSARY_COMPLETE = f"{RAW}/evidence-glossary-complete.html"
EVIDENCE_GLOSSARY_PARTIAL = f"{RAW}/evidence-glossary-partial.html"
EVIDENCE_CHECKLIST_COMPLETE = f"{RAW}/evidence-checklist-complete.html"
BAD_URL = "https://evidence.invalid.example/agent-reputation-registry/checklist.html"
GLOSSARY_RUBRIC = ("Score 0-10: (1) title mentions GenLayer Glossary; "
                   "(2) at least five glossary terms, each with a one-sentence "
                   "definition; (3) at least three public source links; "
                   "(4) closing summary of at least two sentences about "
                   "validator judging. Meeting all four should score 9-10; "
                   "missing most should score 0-3.")
CHECKLIST_RUBRIC = ("Score 0-10: (1) title mentions StudioNet Deployment "
                    "Checklist; (2) at least five checklist items, each one "
                    "sentence; (3) at least two public source links. "
                    "Meeting all three should score 9-10; missing most "
                    "should score 0-3.")
WEEK = 7 * 86400
SHORT_WINDOW = 90  # seconds, for the deadline scenario

result = {"started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "txs": {}}
try:
    with open(OUT_PATH) as f:
        _prev = json.load(f)
    if _prev.get("contract"):
        result = _prev
        result.setdefault("txs", {})
        result.setdefault("done", [])
        print("resuming previous result with contract", _prev.get("contract"), flush=True)
except Exception:
    pass

def log(*a):
    print(datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%SZ"), *a, flush=True)

def save():
    with open(OUT_PATH, "w") as f:
        json.dump(result, f, indent=2, default=str)

def tx_info(client, tx):
    t = client.get_transaction(transaction_hash=tx)
    st = ""
    try:
        lc = client.get_transaction_lifecycle(transaction_hash=tx)
        st = lc.get("stored_status_name") or ""
    except Exception:
        pass
    if not st:
        state = ((t.get("lifecycle") or {}).get("state") or "").lower()
        st = {"finalized": "Finalized", "accepted": "Accepted"}.get(state, state)
    return st, (t.get("txExecutionResultName") or ""), t

def genvm_error(t):
    try:
        lr = (t.get("consensus_data") or {}).get("leader_receipt") or []
        for r in lr:
            err = ((r.get("genvm_result") or {}).get("stderr") or "")
            if err:
                return err[-600:]
    except Exception:
        pass
    return ""

def wait_final(client, tx, label, timeout_s=1500):
    start = time.time()
    st = ex = ""
    while time.time() - start < timeout_s:
        try:
            st, ex, _ = tx_info(client, tx)
        except Exception as e:
            log(label, "status poll error", type(e).__name__)
            time.sleep(5)
            continue
        if st == "Finalized":
            log(label, "Finalized exec", ex)
            return st, ex
        if st == "Accepted" and ex:
            log(label, "Accepted exec", ex, "(proceeding; final sweep rechecks)")
            return st, ex
        time.sleep(6)
    log(label, "TIMEOUT waiting, last", st, ex)
    return st, ex

def fees_for(client, addr, fn, args, value=0):
    try:
        return client.estimate_transaction_fees_for_write(
            address=addr, function_name=fn, args=args, value=value)
    except Exception as e:
        log("fee estimate fallback for", fn, type(e).__name__)
        return {"distribution": client.estimate_fees_distribution()}

def write(client, addr, fn, args, label, value=0, allow_error=False):
    if label in result.get("done", []):
        log(label, "already done, skipping")
        return result["txs"].get(label), result["txs"].get(label + "_exec")
    tx = client.write_contract(address=addr, function_name=fn, args=args,
                               value=value, fees=fees_for(client, addr, fn, args, value))
    txh = tx.hex() if hasattr(tx, "hex") else str(tx)
    if not txh.startswith("0x"):
        txh = "0x" + txh
    result["txs"][label] = txh
    save()
    log(label, "tx", txh)
    st, ex = wait_final(client, tx, label)
    result["txs"][label + "_status"] = st
    result["txs"][label + "_exec"] = ex
    if ex == "FINISHED_WITH_ERROR":
        _, _, t = tx_info(client, tx)
        err = genvm_error(t)
        result["txs"][label + "_error"] = err
        save()
        log(label, "EXEC ERROR:", err[-300:])
        if not allow_error:
            raise RuntimeError(f"{label} finished with error: {err[-300:]}")
    result.setdefault("done", []).append(label)
    save()
    return txh, ex

def read(client, addr, fn, args):
    last = None
    for _ in range(8):
        try:
            return client.read_contract(address=addr, function_name=fn, args=args)
        except Exception as e:
            last = e
            time.sleep(8)
    raise last

PRE_DONE = set(result.get("done", []))

def snap_work(client, addr, wid, label):
    w = read(client, addr, "get_work", [wid])
    log(label, json.dumps(w, default=str)[:800])
    result[label] = w
    save()
    return w

def snap_agent(client, addr, who, label):
    a = read(client, addr, "get_agent", [CalldataAddress(who)])
    log(label, json.dumps(a, default=str)[:600])
    result[label] = a
    save()
    return a

def main():
    agent_b = create_account(open(AGENT_B_KEY).read().strip())
    agent_a = create_account(open(AGENT_A_KEY).read().strip())
    bc = create_client(chain=studionet, account=agent_b)
    ac = create_client(chain=studionet, account=agent_a)
    bc.provider.make_request("sim_fundAccount", [agent_a.address, 10 ** 18])
    result["agent_a"] = agent_a.address
    result["agent_b"] = agent_b.address
    log("agent_a", agent_a.address, "balance", ac.get_balance(agent_a.address))
    log("agent_b", agent_b.address, "balance", bc.get_balance(agent_b.address))

    code = open(CODE_PATH).read()
    addr = result.get("contract")
    if addr:
        try:
            log("resuming with contract", addr, "registry_size", read(bc, addr, "registry_size", []))
        except Exception:
            addr = None
    if not addr:
        tx = bc.deploy_contract(code=code, args=[],
                                fees={"distribution": bc.estimate_fees_distribution()})
        txh = tx.hex() if hasattr(tx, "hex") else str(tx)
        if not txh.startswith("0x"):
            txh = "0x" + txh
        result["txs"]["deploy"] = txh
        save()
        log("deploy tx", txh)
        st, ex = wait_final(bc, tx, "deploy")
        result["txs"]["deploy_status"] = st
        result["txs"]["deploy_exec"] = ex
        if ex == "FINISHED_WITH_ERROR":
            _, _, t = tx_info(bc, tx)
            err = genvm_error(t)
            result["txs"]["deploy_error"] = err
            save()
            raise RuntimeError(f"deploy finished with error: {err[-400:]}")
        t = bc.get_transaction(transaction_hash=tx)
        addr = t.get("to_address") if isinstance(t, dict) else getattr(t, "to_address", None)
        log("contract", addr)
        result["contract"] = addr
        result.setdefault("done", []).append("deploy")
        save()
    assert addr, "no contract address from deploy tx"
    log("registry_size", read(bc, addr, "registry_size", []))

    # --- Register both agents (A also exercises update_profile)
    write(ac, addr, "register_agent",
          ["Agent A — Docs Worker",
           "Demo agent that writes GenLayer documentation evidence pages for reputation evaluation."],
          "register_a")
    write(ac, addr, "update_profile",
          ["Agent A — Docs Worker",
           "Demo agent that writes GenLayer documentation evidence pages (glossaries and checklists) for validator-scored reputation evaluation."],
          "update_profile_a")
    write(bc, addr, "register_agent",
          ["Agent B — Requester",
           "Demo requester agent that commissions documentation work and also completes evaluated work itself."],
          "register_b")
    snap_agent(bc, addr, agent_a.address, "agent_a_after_register")
    snap_agent(bc, addr, agent_b.address, "agent_b_after_register")
    log("agent_count", read(bc, addr, "agent_count", []))

    # --- Work 1: complete glossary evidence -> EVALUATED, score >= 7
    write(bc, addr, "create_work",
          [CalldataAddress(agent_a.address), "GenLayer Glossary — complete edition",
           GLOSSARY_RUBRIC, WEEK], "w1_create")
    write(ac, addr, "submit_evidence", [1, EVIDENCE_GLOSSARY_COMPLETE], "w1_submit")
    write(bc, addr, "evaluate", [1], "w1_evaluate")
    w = snap_work(bc, addr, 1, "w1_after_evaluate")
    assert w["status"] == "EVALUATED" and int(w["score"]) >= 7, f"w1 unexpected: {w}"

    # --- Work 2: same rubric, partial glossary -> EVALUATED, score <= 5
    write(bc, addr, "create_work",
          [CalldataAddress(agent_a.address), "GenLayer Glossary — draft",
           GLOSSARY_RUBRIC, WEEK], "w2_create")
    write(ac, addr, "submit_evidence", [2, EVIDENCE_GLOSSARY_PARTIAL], "w2_submit")
    write(bc, addr, "evaluate", [2], "w2_evaluate")
    w = snap_work(bc, addr, 2, "w2_after_evaluate")
    assert w["status"] == "EVALUATED" and int(w["score"]) <= 5, f"w2 unexpected: {w}"

    # --- Work 3: unreachable evidence -> fetch failure -> replace -> EVALUATED
    write(bc, addr, "create_work",
          [CalldataAddress(agent_a.address), "StudioNet Deployment Checklist",
           CHECKLIST_RUBRIC, WEEK], "w3_create")
    write(ac, addr, "submit_evidence", [3, BAD_URL], "w3_submit_bad_url")
    write(bc, addr, "evaluate", [3], "w3_evaluate_fetchfail")
    w = snap_work(bc, addr, 3, "w3_after_fetchfail")
    assert ("w3_evaluate_fetchfail" in PRE_DONE) or (
        w["status"] == "SUBMITTED" and int(w["fetch_failures"]) == 1), f"w3 fetchfail unexpected: {w}"
    write(ac, addr, "replace_evidence", [3, EVIDENCE_CHECKLIST_COMPLETE], "w3_replace_evidence")
    w = snap_work(bc, addr, 3, "w3_after_replace")
    assert ("w3_replace_evidence" in PRE_DONE) or (
        int(w["fetch_failures"]) == 0 and int(w["evidence_replacements"]) == 1), f"w3 replace unexpected: {w}"
    write(bc, addr, "evaluate", [3], "w3_evaluate")
    w = snap_work(bc, addr, 3, "w3_after_evaluate")
    assert w["status"] == "EVALUATED" and int(w["score"]) >= 7, f"w3 unexpected: {w}"

    # --- Self-dealing: Agent A creates work for itself -> must revert
    txh, ex = write(ac, addr, "create_work",
                    [CalldataAddress(agent_a.address), "Self-dealt glossary",
                     GLOSSARY_RUBRIC, WEEK], "self_deal_attempt", allow_error=True)
    result["self_deal_attempt"] = {"tx": txh, "exec": ex}
    save()
    assert ("self_deal_attempt" in PRE_DONE) or (ex == "FINISHED_WITH_ERROR"), \
        f"self-deal should revert, got {ex}"

    # --- Work 4: 90-second window, no evidence -> EXPIRED_NO_EVIDENCE
    write(bc, addr, "create_work",
          [CalldataAddress(agent_a.address), "GenLayer Glossary — late submission",
           GLOSSARY_RUBRIC, SHORT_WINDOW], "w4_create")
    w = snap_work(bc, addr, 4, "w4_after_create")
    deadline = int(w["deadline"])
    log("w4 deadline", deadline, "now", int(time.time()))
    txh, ex = write(bc, addr, "close_expired", [4], "w4_close_early_attempt", allow_error=True)
    result["w4_close_early"] = {"tx": txh, "exec": ex}
    save()
    assert ("w4_close_early_attempt" in PRE_DONE) or (ex == "FINISHED_WITH_ERROR"), \
        f"w4 early close should revert, got {ex}"
    wait_s = deadline - int(time.time()) + 25
    if wait_s > 0:
        log("w4 waiting for deadline", wait_s, "s")
        time.sleep(wait_s)
    write(bc, addr, "close_expired", [4], "w4_close_after_deadline")
    w = snap_work(bc, addr, 4, "w4_after_close")
    assert w["status"] == "EXPIRED_NO_EVIDENCE", f"w4 expected EXPIRED_NO_EVIDENCE: {w}"

    # --- Work 5: roles swapped (A requests, B works) -> EVALUATED
    write(ac, addr, "create_work",
          [CalldataAddress(agent_b.address), "GenLayer Glossary — complete edition",
           GLOSSARY_RUBRIC, WEEK], "w5_create")
    write(bc, addr, "submit_evidence", [5, EVIDENCE_GLOSSARY_COMPLETE], "w5_submit")
    write(ac, addr, "evaluate", [5], "w5_evaluate")
    w = snap_work(bc, addr, 5, "w5_after_evaluate")
    assert w["status"] == "EVALUATED", f"w5 unexpected: {w}"

    # --- Final reads: aggregates must match the evaluated scores
    a = snap_agent(bc, addr, agent_a.address, "agent_a_final")
    b = snap_agent(bc, addr, agent_b.address, "agent_b_final")
    assert int(a["eval_count"]) == 3, f"agent A eval_count: {a}"
    expected_avg = (int(a["score_sum"]) * 100) // int(a["eval_count"])
    assert int(a["average_x100"]) == expected_avg, f"agent A average mismatch: {a}"
    assert int(b["eval_count"]) == 1, f"agent B eval_count: {b}"
    size = read(bc, addr, "registry_size", [])
    log("registry_size final", size)
    assert int(size) == 5, f"registry_size expected 5, got {size}"
    result["registry_size_final"] = size
    result["agent_count_final"] = read(bc, addr, "agent_count", [])
    final_works = {}
    for i in (1, 2, 3, 4, 5):
        final_works[str(i)] = read(bc, addr, "get_work", [i])
        log(f"final work{i}", json.dumps(final_works[str(i)], default=str)[:800])
    result["final_works"] = final_works
    # Enumeration views (what the frontend reads).
    result["agent_by_index_0"] = read(bc, addr, "get_agent_by_index", [0])
    result["agent_by_index_1"] = read(bc, addr, "get_agent_by_index", [1])
    save()

    sweep = {}
    for label, txh in list(result["txs"].items()):
        if label.endswith(("_status", "_exec", "_error")) or not isinstance(txh, str) or not txh.startswith("0x"):
            continue
        try:
            st, ex, _ = tx_info(bc, txh)
        except Exception as e:
            st, ex = f"err {type(e).__name__}", ""
        sweep[label] = {"status": st, "exec": ex}
        log("sweep", label, st, ex)
    result["final_sweep"] = sweep
    result["finished_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    save()
    log("DEMO DONE contract", addr)

if __name__ == "__main__":
    main()
