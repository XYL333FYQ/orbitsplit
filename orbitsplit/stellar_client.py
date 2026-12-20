"""Stellar testnet client: atomic split payments and claimable-balance escrow.

Everything here uses classic Stellar operations — no Soroban contract to
deploy, audit, or pay rent for:

- A split payout is ONE transaction with N payment operations. Stellar
  applies it atomically: either every recipient is paid or none is.
- Escrow is a claimable balance with two claimants and time predicates:
  the worker may claim before the deadline; after the deadline only the
  payer may reclaim. The ledger enforces the deadline, not our server.
"""

from __future__ import annotations

import base64
import json
import urllib.request
from dataclasses import dataclass

from stellar_sdk import (
    Asset,
    ClaimPredicate,
    Claimant,
    HashMemo,
    Keypair,
    Network,
    Server,
    TransactionBuilder,
)

from .policy import invoice_memo_hash, split_stroops, stroops_to_xlm

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"
EXPLORER_TX = "https://stellar.expert/explorer/testnet/tx/{}"


@dataclass
class TxResult:
    hash: str
    ledger: int

    @property
    def explorer_url(self) -> str:
        return EXPLORER_TX.format(self.hash)


class StellarClient:
    def __init__(self, horizon_url: str = HORIZON_TESTNET):
        self.server = Server(horizon_url)
        self.horizon_url = horizon_url.rstrip("/")
        self.passphrase = Network.TESTNET_NETWORK_PASSPHRASE

    # -- accounts ------------------------------------------------------
    @staticmethod
    def new_keypair() -> Keypair:
        return Keypair.random()

    def fund_with_friendbot(self, public_key: str) -> None:
        """Create + fund a testnet account (10,000 test XLM, free).

        Friendbot occasionally drops connections, so retry with backoff.
        An already-funded account is success, not an error.
        """
        import time
        import urllib.error

        url = f"{FRIENDBOT}/?addr={public_key}"
        last_exc: Exception | None = None
        for attempt in range(5):
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "orbitsplit/0.1 (+stellar testnet demo)"},
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    if resp.status == 200:
                        return
                    last_exc = RuntimeError(f"friendbot returned {resp.status}")
            except urllib.error.HTTPError as exc:
                if exc.code == 400:  # already funded / account exists
                    return
                last_exc = exc
            except Exception as exc:  # connection dropped, timeout, ...
                last_exc = exc
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"friendbot funding failed: {last_exc}")

    def balance_stroops(self, public_key: str) -> int:
        from .policy import xlm_to_stroops

        account = self.server.accounts().account_id(public_key).call()
        for bal in account["balances"]:
            if bal["asset_type"] == "native":
                return xlm_to_stroops(bal["balance"])
        return 0

    # -- payments ------------------------------------------------------
    def _submit(self, source: Keypair, builder: TransactionBuilder) -> TxResult:
        tx = builder.set_timeout(180).build()
        tx.sign(source)
        resp = self.server.submit_transaction(tx)
        return TxResult(hash=resp["hash"], ledger=resp["ledger"])

    def atomic_split_payment(
        self,
        payer: Keypair,
        recipients: list[str],
        weights_bps: list[int],
        total_stroops: int,
        invoice_id: str,
    ) -> TxResult:
        """Pay every recipient their share in a single atomic transaction."""
        if len(recipients) != len(weights_bps):
            raise ValueError("recipients/weights length mismatch")
        parts = split_stroops(total_stroops, weights_bps)
        source_account = self.server.load_account(payer.public_key)
        builder = TransactionBuilder(
            source_account=source_account,
            network_passphrase=self.passphrase,
            base_fee=100,
        ).add_memo(HashMemo(invoice_memo_hash(invoice_id)))
        for dest, part in zip(recipients, parts):
            builder.append_payment_op(
                destination=dest,
                asset=Asset.native(),
                amount=stroops_to_xlm(part),
            )
        return self._submit(payer, builder)

    # -- escrow --------------------------------------------------------
    def create_escrow(
        self,
        payer: Keypair,
        worker_public_key: str,
        amount_stroops: int,
        deadline_unix: int,
        invoice_id: str,
    ) -> tuple[TxResult, str]:
        """Lock funds the worker can claim before ``deadline_unix``.

        After the deadline the worker's predicate is false and only the
        payer's reclaim predicate (NOT before-deadline) is true.
        Returns (tx, claimable_balance_id).
        """
        claimants = [
            Claimant(
                destination=worker_public_key,
                predicate=ClaimPredicate.predicate_before_absolute_time(deadline_unix),
            ),
            Claimant(
                destination=payer.public_key,
                predicate=ClaimPredicate.predicate_not(
                    ClaimPredicate.predicate_before_absolute_time(deadline_unix)
                ),
            ),
        ]
        source_account = self.server.load_account(payer.public_key)
        builder = (
            TransactionBuilder(
                source_account=source_account,
                network_passphrase=self.passphrase,
                base_fee=100,
            )
            .add_memo(HashMemo(invoice_memo_hash(invoice_id)))
            .append_create_claimable_balance_op(
                asset=Asset.native(),
                amount=stroops_to_xlm(amount_stroops),
                claimants=claimants,
            )
        )
        result = self._submit(payer, builder)
        balance_id = self._claimable_balance_id(
            worker_public_key, payer.public_key, amount_stroops, result.ledger
        )
        return result, balance_id

    def claim_escrow(self, claimant: Keypair, balance_id: str) -> TxResult:
        source_account = self.server.load_account(claimant.public_key)
        builder = TransactionBuilder(
            source_account=source_account,
            network_passphrase=self.passphrase,
            base_fee=100,
        ).append_claim_claimable_balance_op(balance_id=balance_id)
        return self._submit(claimant, builder)

    def _claimable_balance_id(
        self, worker: str, sponsor: str, amount_stroops: int, ledger: int
    ) -> str:
        # Horizon operation records do not carry the balance id, so look
        # it up by claimant and match sponsor + amount + creation ledger.
        from .policy import xlm_to_stroops

        data = self._get_json(
            f"/claimable_balances?claimant={worker}&order=desc&limit=20"
        )
        for rec in data["_embedded"]["records"]:
            if (
                rec.get("sponsor") == sponsor
                and rec.get("asset") == "native"
                and xlm_to_stroops(rec["amount"]) == amount_stroops
                and rec.get("last_modified_ledger", ledger) >= ledger
            ):
                return rec["id"]
        raise RuntimeError("claimable balance not found on Horizon")

    # -- verification --------------------------------------------------
    def _get_json(self, path: str) -> dict:
        req = urllib.request.Request(
            self.horizon_url + path, headers={"Accept": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())

    def verify_split_payment(
        self,
        tx_hash: str,
        invoice_id: str,
        expected: list[tuple[str, int]],
    ) -> bool:
        """Check a tx on Horizon: right memo, right legs, right amounts.

        ``expected`` is [(destination, stroops), ...]. This is what a
        paid API calls before serving: the chain is the receipt.
        """
        from .policy import xlm_to_stroops

        try:
            tx = self._get_json(f"/transactions/{tx_hash}")
        except Exception:
            return False
        if not tx.get("successful"):
            return False
        if tx.get("memo_type") != "hash":
            return False
        memo = base64.b64decode(tx.get("memo", ""))
        if memo != invoice_memo_hash(invoice_id):
            return False
        ops = self._get_json(f"/transactions/{tx_hash}/operations")
        payments = [
            (op["to"], xlm_to_stroops(op["amount"]))
            for op in ops["_embedded"]["records"]
            if op["type"] == "payment" and op.get("asset_type") == "native"
        ]
        return sorted(payments) == sorted(expected)
