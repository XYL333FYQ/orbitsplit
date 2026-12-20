"""OrbitSplit CLI. `python -m orbitsplit demo` runs the whole story
on Stellar testnet with fresh throwaway accounts and prints the
transaction hashes judges can verify.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer

from .policy import BudgetPolicy, split_stroops, stroops_to_xlm, xlm_to_stroops
from .server import PaidReportService, make_handler, serve
from .stellar_client import StellarClient


def _get(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def run_demo(evidence_path: str | None = None) -> dict:
    client = StellarClient()
    run_id = uuid.uuid4().hex[:8]
    print(f"== OrbitSplit demo (Stellar testnet, run {run_id}) ==")

    # Fresh throwaway accounts: the paying agent, API provider,
    # platform taking a fee, and a worker paid via escrow.
    agent = client.new_keypair()
    provider = client.new_keypair()
    platform = client.new_keypair()
    worker = client.new_keypair()
    for name, kp in [("agent", agent), ("provider", provider),
                     ("platform", platform), ("worker", worker)]:
        client.fund_with_friendbot(kp.public_key)
        print(f"funded {name}: {kp.public_key}")

    policy = BudgetPolicy(
        max_per_payment_stroops=xlm_to_stroops("5"),
        max_total_stroops=xlm_to_stroops("20"),
        allowlist=frozenset({provider.public_key, platform.public_key,
                             worker.public_key}),
    )
    evidence: dict = {
        "run_id": run_id,
        "network": "stellar-testnet",
        "accounts": {
            "agent": agent.public_key,
            "provider": provider.public_key,
            "platform": platform.public_key,
            "worker": worker.public_key,
        },
        "transactions": {},
    }

    # 1) Pay-per-call API: 402 -> atomic split payment -> verified 200.
    invoice_id = f"report-{run_id}"
    price = xlm_to_stroops("2.5")
    service = PaidReportService(
        client, provider.public_key, platform.public_key,
        price_stroops=price, provider_bps=9000, invoice_id=invoice_id,
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        status, body = _get(f"http://127.0.0.1:{port}/report")
        print(f"\nGET /report -> {status} invoice {body['invoice_id']} "
              f"price {body['price_xlm']} XLM split "
              f"{[leg['amount_xlm'] for leg in body['split']]}")
        assert status == 402

        parts = split_stroops(price, service.weights)
        policy.check_split([provider.public_key, platform.public_key], parts)
        tx = client.atomic_split_payment(
            agent, [provider.public_key, platform.public_key],
            service.weights, price, invoice_id,
        )
        policy.record(price)
        print(f"atomic split payment: {tx.hash}\n  {tx.explorer_url}")
        evidence["transactions"]["atomic_split"] = tx.hash

        status, body = _get(f"http://127.0.0.1:{port}/report?tx={tx.hash}")
        print(f"GET /report?tx=... -> {status}: {body.get('report', body)}")
        assert status == 200

        status, body = _get(f"http://127.0.0.1:{port}/report?tx={tx.hash}")
        print(f"replay same tx -> {status}: {body.get('error')}")
        assert status == 409
    finally:
        httpd.shutdown()

    # 2) Escrow the worker claims before the deadline.
    escrow_amount = xlm_to_stroops("3")
    policy.check(worker.public_key, escrow_amount)
    deadline = int(time.time()) + 3600
    tx, balance_id = client.create_escrow(
        agent, worker.public_key, escrow_amount, deadline, f"task-{run_id}"
    )
    policy.record(escrow_amount)
    print(f"\nescrow created: {tx.hash}\n  balance {balance_id}")
    evidence["transactions"]["escrow_create"] = tx.hash
    evidence["escrow_balance_id"] = balance_id

    before = client.balance_stroops(worker.public_key)
    tx = client.claim_escrow(worker, balance_id)
    after = client.balance_stroops(worker.public_key)
    print(f"worker claimed: {tx.hash}\n  {tx.explorer_url}")
    print(f"worker balance {stroops_to_xlm(before)} -> "
          f"{stroops_to_xlm(after)} XLM")
    assert after - before >= escrow_amount - xlm_to_stroops("0.001")
    evidence["transactions"]["escrow_claim"] = tx.hash

    # 3) Escrow nobody claims: after a short deadline the payer reclaims.
    reclaim_amount = xlm_to_stroops("1")
    short_deadline = int(time.time()) + 12
    tx, balance_id2 = client.create_escrow(
        agent, worker.public_key, reclaim_amount, short_deadline,
        f"task-expire-{run_id}",
    )
    print(f"\nshort escrow created: {tx.hash} (deadline +12s)")
    evidence["transactions"]["escrow_expire_create"] = tx.hash
    wait = short_deadline - int(time.time()) + 6
    print(f"waiting {wait}s for the deadline to pass...")
    time.sleep(max(wait, 0))
    tx = client.claim_escrow(agent, balance_id2)
    print(f"payer reclaimed after deadline: {tx.hash}\n  {tx.explorer_url}")
    evidence["transactions"]["escrow_reclaim"] = tx.hash

    print(f"\nagent spent under policy: "
          f"{stroops_to_xlm(policy.spent_stroops)} XLM "
          f"(cap {stroops_to_xlm(policy.max_total_stroops)})")
    print("demo OK: 402 -> atomic split -> verified; escrow claim; "
          "escrow reclaim")
    if evidence_path:
        with open(evidence_path, "w") as fh:
            json.dump(evidence, fh, indent=2)
        print(f"evidence written to {evidence_path}")
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(prog="orbitsplit")
    sub = parser.add_subparsers(dest="cmd", required=True)
    demo = sub.add_parser("demo", help="full testnet end-to-end demo")
    demo.add_argument("--evidence", default=None,
                      help="write public keys + tx hashes to this JSON file")
    srv = sub.add_parser("serve", help="run the paid API standalone")
    srv.add_argument("--provider", required=True)
    srv.add_argument("--platform", required=True)
    srv.add_argument("--price-xlm", default="2.5")
    srv.add_argument("--provider-bps", type=int, default=9000,
                     help="provider share in basis points (default 9000 = 90%%)")
    srv.add_argument("--invoice-id", default="report-0001")
    srv.add_argument("--host", default=os.environ.get("ORBITSPLIT_HOST", "127.0.0.1"))
    srv.add_argument("--port", type=int,
                     default=int(os.environ.get("ORBITSPLIT_PORT", "8402")))
    srv.add_argument("--db", default=os.environ.get("ORBITSPLIT_DB", "orbitsplit.db"),
                     help="SQLite replay-store path (default orbitsplit.db)")
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("ORBITSPLIT_LOG", "INFO"),
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")

    if args.cmd == "demo":
        run_demo(args.evidence)
    elif args.cmd == "serve":
        if not 0 < args.provider_bps < 10_000:
            parser.error("--provider-bps must be between 1 and 9999")
        service = PaidReportService(
            StellarClient(), args.provider, args.platform,
            price_stroops=xlm_to_stroops(args.price_xlm),
            provider_bps=args.provider_bps,
            invoice_id=args.invoice_id,
            db_path=args.db,
        )
        serve(service, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
