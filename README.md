# OrbitSplit — agent payments on Stellar, split atomically, escrowed by the ledger

**Who it's for:** AI agents that need to pay for API calls and task work,
and the providers/platforms/workers on the other side of those payments.

Agents got wallets in 2026, but paying is still the easy part. The hard
parts are: *split one invoice between a provider and a platform without
either side trusting the other to forward funds*, *pay a worker only if
they deliver before a deadline, with an automatic refund path*, and
*stop an autonomous agent from overspending*. OrbitSplit does all three
with classic Stellar operations — no Soroban contract to deploy or audit:

1. **Pay-per-call API (HTTP 402).** `GET /report` returns `402` with an
   invoice: price, split legs, and a hash memo binding payment to invoice.
2. **Atomic split payment.** The agent pays provider (90%) and platform
   (10%) in **one transaction with two payment operations**. Stellar
   applies it atomically — both are paid or neither is. The server then
   verifies memo + every leg on Horizon before serving, and records the
   tx hash so a payment cannot be replayed.
3. **Time-locked escrow.** For async task work, funds go into a
   **claimable balance** with two claimants: the worker may claim before
   the deadline; after it, only the payer may reclaim
   (`NOT before-deadline` predicate). The ledger enforces the deadline,
   not our server.
4. **Budget policy.** Per-payment cap, total cap, destination allowlist.
   The cap applies to the whole split, so an agent can't dodge it by
   slicing one payment into many. All money math is integer stroops.

## Architecture

```mermaid
sequenceDiagram
    participant Agent
    participant API as Paid API (server.py)
    participant Horizon as Stellar testnet (Horizon)
    Agent->>API: GET /report
    API-->>Agent: 402 + invoice (price, 90/10 split, hash memo)
    Agent->>Horizon: ONE tx, two payment ops (atomic split)
    Agent->>API: GET /report?tx=<hash>
    API->>Horizon: verify memo + every leg
    API->>API: claim tx hash in SQLite replay store
    API-->>Agent: 200 report (replay of same tx -> 409)
```

Escrow path: payer creates a claimable balance (worker claims before the
deadline, payer reclaims after it — predicates enforced by the ledger).
Budget policy (per-payment cap, total cap, allowlist) is checked
client-side before the agent signs anything.

## How to run

Requires Python 3.10+ and internet access to Stellar testnet
(Horizon + Friendbot). No API keys, no secrets, no real funds.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m orbitsplit demo --evidence evidence.json
```

That one demo command creates four fresh testnet accounts (agent,
provider, platform, worker), funds them via Friendbot, and runs the
full story: 402 → atomic split → Horizon-verified 200 → replay blocked
(409) → escrow created → worker claims → second escrow expires →
payer reclaims. It prints every transaction hash.

Offline unit tests (money math, policy, invoice, replay):

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Run the paid API standalone:

```bash
.venv/bin/python -m orbitsplit serve --provider G... --platform G... \
    --price-xlm 2.5 --provider-bps 9000 --port 8402 --db orbitsplit.db
curl localhost:8402/health   # {"status": "ok", "redeemed": 0}
curl localhost:8402/report   # 402 + invoice until paid
```

`serve` options: `--host/--port/--db/--invoice-id/--provider-bps`, or env
`ORBITSPLIT_HOST/ORBITSPLIT_PORT/ORBITSPLIT_DB/ORBITSPLIT_LOG`.
Redeemed tx hashes persist in SQLite (`--db`), so replay protection
survives restarts.

## Verified on Stellar testnet

From a real demo run on 2026-12-20 (run `4880012e`, see
[`evidence.json`](evidence.json) for accounts):

| Step | Transaction |
| --- | --- |
| Atomic split, 2.5 XLM → 2.25 provider + 0.25 platform | [`607061bc…e9fbc`](https://stellar.expert/explorer/testnet/tx/607061bc346a421e0d20d3287d84244308f7fd690018dc3697c282304fce9fbc) |
| Escrow created, 3 XLM, worker-claimable for 1h | [`ab378bed…5c56`](https://stellar.expert/explorer/testnet/tx/ab378bed1fce8679c47bcc6b72078c9bfce2b92fb0e9f2abecd1c8497504b69f) |
| Worker claims escrow (balance 10000 → 10002.99999 XLM) | [`bd3aa448…ea6`](https://stellar.expert/explorer/testnet/tx/bd3aa448a1e92d893eebbd31c3f7be5265e16913c285e9dd9ee2c5027e904ea6) |
| Short escrow created, 1 XLM, 12s deadline | [`04f9e463…8f88`](https://stellar.expert/explorer/testnet/tx/04f9e4639ff025cf491a659227fd9ae5e1c2b5a548b6fb332cc97fc53e517e6e) |
| Payer reclaims after deadline | [`fc631723…2240`](https://stellar.expert/explorer/testnet/tx/fc6317238481cce3551ffcbe2b4e9ec8a25980f4dcb119a209b68e2992e12233) |

## Layout

- `orbitsplit/policy.py` — stroop-exact split math + budget policy (pure, tested offline)
- `orbitsplit/stellar_client.py` — Friendbot funding, atomic split tx, claimable-balance escrow, Horizon verification
- `orbitsplit/server.py` — the 402 paid API (stdlib HTTP, `/health`, logging)
- `orbitsplit/store.py` — SQLite replay store (redeem-once, survives restarts)
- `orbitsplit/cli.py` — `demo` and `serve` commands
- `tests/` — 16 offline unit tests

## Honest limitations

- **Testnet XLM, not a stablecoin.** The split/escrow mechanics are
  asset-agnostic, but this build settles in native XLM on testnet.
  Mainnet + USDC would need trustlines and real key management.
- **x402-style, not the x402 protocol.** The 402 invoice shape is ours;
  we don't claim wire compatibility with x402/MPP facilitators.
- **Demo keys are throwaway.** The demo generates fresh keypairs in
  memory and never persists secrets. Production use needs a real signer
  (e.g. delegated smart-account auth) — the policy layer is where caps
  and allowlists would bind to it.
- **Replay store is single-node SQLite** in `serve` mode; a
  multi-instance deployment needs shared storage.
- Built during the Stellar Hacks: Full Orbit window (Dec 14–29, 2026)
  with AI assistance; all on-chain claims above are verifiable from the
  transaction hashes.

## License

MIT — see [LICENSE](LICENSE).
