"""A pay-per-call API that answers HTTP 402 until Stellar says paid.

Flow (x402-style, Stellar-native settlement):
  1. GET /report            -> 402 + invoice {price, split, memo}
  2. Agent pays on testnet  -> one atomic split transaction
  3. GET /report?tx=<hash>  -> server verifies the tx on Horizon
                               (memo + every split leg), serves once,
                               and records the hash so it cannot replay.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .policy import split_stroops, stroops_to_xlm
from .stellar_client import StellarClient


class PaidReportService:
    """Invoice + verification logic, transport-independent for testing."""

    def __init__(
        self,
        client: StellarClient,
        provider: str,
        platform: str,
        price_stroops: int,
        provider_bps: int = 9000,
        invoice_id: str = "report-0001",
        used_tx_path: str | None = None,
    ):
        self.client = client
        self.provider = provider
        self.platform = platform
        self.price_stroops = price_stroops
        self.weights = [provider_bps, 10_000 - provider_bps]
        self.invoice_id = invoice_id
        self.used_tx_path = used_tx_path
        self._used: set[str] = set()
        self._lock = threading.Lock()
        if used_tx_path and os.path.exists(used_tx_path):
            with open(used_tx_path) as fh:
                self._used = set(json.load(fh))

    def invoice(self) -> dict:
        parts = split_stroops(self.price_stroops, self.weights)
        return {
            "error": "payment_required",
            "invoice_id": self.invoice_id,
            "network": "stellar-testnet",
            "asset": "XLM",
            "price_xlm": stroops_to_xlm(self.price_stroops),
            "split": [
                {"to": self.provider, "role": "provider",
                 "amount_xlm": stroops_to_xlm(parts[0])},
                {"to": self.platform, "role": "platform",
                 "amount_xlm": stroops_to_xlm(parts[1])},
            ],
            "memo": "sha256('orbitsplit:' + invoice_id) as hash memo",
            "how_to_pay": "one transaction, two payment ops, hash memo; "
                          "then retry with ?tx=<transaction_hash>",
        }

    def expected_legs(self) -> list[tuple[str, int]]:
        parts = split_stroops(self.price_stroops, self.weights)
        return [(self.provider, parts[0]), (self.platform, parts[1])]

    def redeem(self, tx_hash: str) -> tuple[int, dict]:
        """Return (http_status, body) for a payment proof."""
        with self._lock:
            if tx_hash in self._used:
                return 409, {"error": "payment_already_redeemed", "tx": tx_hash}
            ok = self.client.verify_split_payment(
                tx_hash, self.invoice_id, self.expected_legs()
            )
            if not ok:
                return 402, {**self.invoice(), "error": "payment_not_verified"}
            self._used.add(tx_hash)
            if self.used_tx_path:
                with open(self.used_tx_path, "w") as fh:
                    json.dump(sorted(self._used), fh)
        return 200, {
            "report": "OrbitSplit demo report: paid, split, and verified "
                      "on Stellar testnet.",
            "invoice_id": self.invoice_id,
            "paid_tx": tx_hash,
        }


def make_handler(service: PaidReportService):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            parsed = urlparse(self.path)
            if parsed.path != "/report":
                return self._send(404, {"error": "not_found"})
            tx = parse_qs(parsed.query).get("tx", [None])[0]
            if not tx:
                return self._send(402, service.invoice())
            status, body = service.redeem(tx)
            return self._send(status, body)

        def _send(self, status: int, body: dict):
            payload = json.dumps(body, indent=2).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # keep demo output clean
            pass

    return Handler


def serve(service: PaidReportService, host: str = "127.0.0.1", port: int = 8402):
    httpd = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"OrbitSplit paid API on http://{host}:{port}/report")
    httpd.serve_forever()
