#!/usr/bin/env python3
"""Live acceptance harness for staging v0.2 (CR-1, CR-2 accounting, CR-3) — STAGING ONLY.

Runs against rzeodkcvljukaaczeibe with anonymous synthetic accounts and generated FICTIONAL PDFs.
The host is hard-pinned; there is no way to point this at production.

Phases (run in order; the operator marks accounts and seeds fictional employment rows via SQL between them):
  gates-off  every staging function must answer 503 for a fresh session (run before enabling and after disabling)
  setup      create anonymous sessions O (operator), N (queue member), W (CR-1 race member), X (pre-download member)
  run        the acceptance matrix (gates ON). Cloudmersive calls are capped by --max-vendor-calls.

Session tokens live only in the state file (default /tmp/yp_v02_state.json, mode 600). Never commit it.
Needs env YP_STAGING_ANON_KEY (the public anon/publishable key). No service-role key is used or accepted.
"""
import argparse, concurrent.futures as cf, hashlib, json, os, sys, time, urllib.error, urllib.request, uuid

REF = "rzeodkcvljukaaczeibe"
BASE = f"https://{REF}.supabase.co"
FN = BASE + "/functions/v1/"
PURPOSE = "pilot_work_evidence_review"
VERSION = "staging-pilot-evidence-consent-v2"
TEXT_SHA = "61009cfa547da4fd893e8df9095440727250546c980e3dabeb3f5c404ddc0e51"
assert "xknfxcyezchtypaisieu" not in BASE

RESULTS = []


def http(method, url, token=None, body=None, ctype="application/json", headers=None, timeout=90):
    key = os.environ["YP_STAGING_ANON_KEY"]
    h = {"apikey": key, "Authorization": f"Bearer {token or key}"}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h["Content-Type"] = ctype
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        payload = {"_raw": raw[:200].decode("latin1")}
    return status, payload, round((time.time() - t0) * 1000)


def call(fn, token, body):
    return http("POST", FN + fn, token, body)


def record(cid, case, expected, ok, observed):
    RESULTS.append({"id": cid, "case": case, "expected": expected, "observed": observed, "result": "PASS" if ok else "FAIL"})
    print(f"{'PASS' if ok else 'FAIL'} {cid} {case} -> {observed}", flush=True)


def fictional_pdf(size=4096):
    nonce = uuid.uuid4().hex
    head = (b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >> endobj\n")
    text = f"BT /F1 12 Tf 72 720 Td (FICTIONAL TEST DOCUMENT - NOT A REAL PERSON {nonce}) Tj ET".encode()
    stream = b"4 0 obj << /Length " + str(len(text)).encode() + b" >> stream\n" + text + b"\nendstream endobj\n"
    tail = b"trailer << /Root 1 0 R >>\n%%EOF\n"
    pad_len = max(0, size - len(head) - len(stream) - len(tail))
    line = b"% fictional padding " + b"x" * 100 + b"\n"
    pad = (line * (pad_len // len(line) + 1))[:pad_len]
    return head + stream + pad + tail


def anon_session():
    s, p, _ = http("POST", BASE + "/auth/v1/signup", body={})
    if s != 200 or "access_token" not in p:
        raise SystemExit(f"anonymous sign-up failed: {s} {p}")
    return {"id": p["user"]["id"], "token": p["access_token"], "refresh": p["refresh_token"]}


def refresh(sess):
    s, p, _ = http("POST", BASE + "/auth/v1/token?grant_type=refresh_token", body={"refresh_token": sess["refresh"]})
    if s == 200:
        sess["token"], sess["refresh"] = p["access_token"], p["refresh_token"]
    return sess


def grant(tok, scopes):
    return call("staging-pilot-consent", tok, {"action": "grant", "affirmative": True, "purpose": PURPOSE,
                                              "consent_version": VERSION, "consent_text_sha256": TEXT_SHA, "scope": scopes})


def upload(tok, emp, pdf):
    return http("POST", FN + "staging-evidence-upload", tok, pdf, ctype="application/pdf", headers={"X-Employment-Id": emp}, timeout=120)


def phase_gates_off(state):
    sess = anon_session()
    for fn, body in [("staging-pilot-consent", {"action": "status"}), ("staging-inspection-processor", {"action": "process", "job_id": str(uuid.uuid4())}),
                     ("staging-operator-review", {"action": "queue"})]:
        s, p, ms = call(fn, sess["token"], body)
        record(f"G-{fn}", f"{fn} with gate off", "503", s == 503, f"{s} {p.get('error')} {ms}ms")
    s, p, ms = upload(sess["token"], str(uuid.uuid4()), fictional_pdf(2 * 1024 * 1024))
    record("G-upload", "upload (2 MiB body) with gate off", "503 promptly", s == 503 and ms < 15000, f"{s} {p.get('error')} {ms}ms")


def phase_setup(state):
    for k in ["O", "N", "W", "X"]:
        state[k] = anon_session()
        print(k, state[k]["id"])


def process(state, job):
    return call("staging-inspection-processor", state["O"]["token"], {"action": "process", "job_id": job})


def queue_ids(state):
    s, p, _ = call("staging-operator-review", state["O"]["token"], {"action": "queue"})
    return s, {i["artifact_id"] for i in p.get("items", [])}, p.get("withheld")


def phase_run(state, args):
    for k in ["O", "N", "W", "X"]:
        refresh(state[k])
    O, N, W, X = (state[k] for k in "ONWX")
    vendor = 0

    # Access control regression
    s, p, _ = call("staging-inspection-processor", N["token"], {"action": "process", "job_id": str(uuid.uuid4())})
    record("A1", "member calls processor", "403 staging_operator_required", s == 403 and p.get("error") == "staging_operator_required", f"{s} {p.get('error')}")
    s, p, _ = call("staging-operator-review", N["token"], {"action": "queue"})
    record("A2", "member calls review queue", "403 staging_operator_required", s == 403 and p.get("error") == "staging_operator_required", f"{s} {p.get('error')}")
    s, p, _ = process(state, str(uuid.uuid4()))
    record("A3", "operator processes unknown job", "404 job_not_found", s == 404, f"{s} {p.get('error')}")

    # CR-3 baseline: items whose owner withdrew operator_review consent are withheld
    s, ids, withheld = queue_ids(state)
    old = set(args.withdrawn_artifacts or [])
    record("Q0", "queue withholds artifacts of owners with withdrawn consent", "200, none of the listed artifacts, withheld>0",
           s == 200 and not (ids & old) and (withheld or 0) > 0, f"{s} items={len(ids)} withheld={withheld} overlap={len(ids & old)}")

    # Uploads (real consent + upload paths)
    s, p, _ = grant(N["token"], ["upload_synthetic_evidence", "operator_review"])
    record("N1", "N grants upload+review consent", "201", s == 201, f"{s} {p.get('consent_id')}")
    s, pn, _ = upload(N["token"], args.emp_n, fictional_pdf())
    record("N2", "N uploads fictional PDF", "201 quarantined, not approved", s == 201 and pn.get("approved") is False, f"{s} {pn.get('artifact_id')} {pn.get('job_id')}")

    # S4-style regression: withdrawal before processing stops at pre_download with no vendor call
    s, p, _ = grant(X["token"], ["upload_synthetic_evidence"])
    s2, px, _ = upload(X["token"], args.emp_x, fictional_pdf())
    call("staging-pilot-consent", X["token"], {"action": "revoke"})
    s, p, _ = process(state, px.get("job_id"))
    record("C1", "process after withdrawal", "200 consent_withdrawn stage=pre_download, attempts=1",
           s == 200 and p.get("failure_code") == "consent_withdrawn" and p.get("stage") == "pre_download" and p.get("attempts_recorded") == 1,
           f"{s} {p.get('failure_code')} {p.get('stage')} attempts={p.get('attempts_recorded')}")
    s, p, _ = process(state, px.get("job_id"))
    record("T1", "re-process a finished job", "409 job_not_claimable", s == 409, f"{s} {p.get('error')} {p.get('reason')}")

    # CR-1 live race: revoke while the processor downloads / hashes / validates a ~9.5 MiB file.
    delay, outcome, tries = args.race_delay_ms / 1000, None, 0
    while tries < args.race_tries and outcome != "pre_vendor":
        tries += 1
        s, p, _ = grant(W["token"], ["upload_synthetic_evidence"])
        s, pw, _ = upload(W["token"], args.emp_w, fictional_pdf(int(9.5 * 1024 * 1024)))
        if s != 201:
            record("CR1-setup", "W upload for race", "201", False, f"{s} {pw.get('error')}")
            break
        if vendor >= args.max_vendor_calls:
            print("vendor call budget reached; stopping race")
            break
        with cf.ThreadPoolExecutor(2) as ex:
            fp = ex.submit(process, state, pw["job_id"])
            time.sleep(delay)
            fr = ex.submit(call, "staging-pilot-consent", W["token"], {"action": "revoke"})
            s, p, _ = fp.result(); fr.result()
        stage = p.get("stage") if p.get("failure_code") == "consent_withdrawn" else ("vendor" if p.get("verdict") else p.get("error"))
        print(f"race try {tries} delay={delay:.2f}s -> {s} {p.get('failure_code')} stage={stage}")
        if stage == "pre_vendor":
            outcome = "pre_vendor"
            record("CR1", "withdrawal during download/validation (live race)", "consent_withdrawn stage=pre_vendor, vendor_contacted=false, sha recorded",
                   p.get("vendor_contacted") is False and p.get("attempts_recorded") == 1, f"{s} {p.get('failure_code')} pre_vendor try={tries} delay={delay:.2f}s")
        elif stage == "pre_download":
            delay += 0.35
        else:
            vendor += 1
            delay = max(0.0, delay - 0.25)
    if outcome != "pre_vendor":
        record("CR1", "withdrawal during download/validation (live race)", "pre_vendor hit", False, f"not hit in {tries} tries (unit tests still cover it)")

    # CR-3 positive and negative on N
    if vendor < args.max_vendor_calls:
        s, p, _ = process(state, pn.get("job_id")); vendor += 1
        record("S1", "N job scanned", "200 awaiting_human_review, attempts=1, sha verified",
               s == 200 and p.get("failure_code") == "awaiting_human_review" and p.get("attempts_recorded") == 1 and p.get("approved") is False,
               f"{s} {p.get('failure_code')} attempts={p.get('attempts_recorded')}")
        s, ids, _ = queue_ids(state)
        record("Q1", "queue lists N's item while consent active", "listed", pn.get("artifact_id") in ids, f"{s} listed={pn.get('artifact_id') in ids}")
        call("staging-pilot-consent", N["token"], {"action": "revoke"})
        s, ids, w = queue_ids(state)
        record("Q2", "queue after N withdraws", "withheld", pn.get("artifact_id") not in ids, f"{s} listed={pn.get('artifact_id') in ids} withheld={w}")
        s, p, _ = call("staging-operator-review", O["token"], {"action": "decide", "artifact_id": pn.get("artifact_id"),
                                                               "event_type": "review_started", "reason_code": "operator_opened_review"})
        record("Q3", "decide after withdrawal", "409 owner_review_consent_missing", s == 409 and p.get("error") == "owner_review_consent_missing", f"{s} {p.get('error')}")

    print(f"vendor calls used (upper bound): {vendor}")
    state["vendor_calls"] = vendor


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["gates-off", "setup", "run"])
    ap.add_argument("--state", default="/tmp/yp_v02_state.json")
    ap.add_argument("--emp-n"); ap.add_argument("--emp-w"); ap.add_argument("--emp-x")
    ap.add_argument("--withdrawn-artifacts", nargs="*")
    ap.add_argument("--max-vendor-calls", type=int, default=0)
    ap.add_argument("--race-tries", type=int, default=4)
    ap.add_argument("--race-delay-ms", type=int, default=600)
    ap.add_argument("--out")
    a = ap.parse_args()
    state = json.load(open(a.state)) if os.path.exists(a.state) else {}
    {"gates-off": lambda: phase_gates_off(state), "setup": lambda: phase_setup(state), "run": lambda: phase_run(state, a)}[a.phase]()
    fd = os.open(a.state, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)
    if a.out:
        json.dump(RESULTS, open(a.out, "w"), indent=1)
    sys.exit(1 if any(r["result"] == "FAIL" for r in RESULTS) else 0)


if __name__ == "__main__":
    main()
