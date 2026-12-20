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
.venv/bin/python -m orbitsplit serve --provider G... --platform G... --price-xlm 2.5
```

## Verified on Stellar testnet

From a real demo run on 2026-12-20 (run `59f9bead`, see
[`evidence.json`](evidence.json) for accounts):

| Step | Transaction |
| --- | --- |
| Atomic split, 2.5 XLM → 2.25 provider + 0.25 platform | [`5c5669b5…ccfe5`](https://stellar.expert/explorer/testnet/tx/5c5669b58a8b38e0db8a02a5ad2233962714f81732e3aecd42d070e6753ccfe5) |
| Escrow created, 3 XLM, worker-claimable for 1h | [`0e633c07…5c56`](https://stellar.expert/explorer/testnet/tx/0e633c078d608acbdcb8bd5c9c34d5c9f8f79151ea99f98d60143050a8125c56) |
| Worker claims escrow (balance 10000 → 10002.99999 XLM) | [`47e6edca…a68`](https://stellar.expert/explorer/testnet/tx/47e6edca759313830e6f36d21cbe7d151719843ce1b05176c07d39045f9e1a68) |
| Short escrow created, 1 XLM, 12s deadline | [`8611f165…8f88`](https://stellar.expert/explorer/testnet/tx/8611f1659fcd10700f7203697be42288ff7fbe3b905bd9943399e26898fc1f88) |
| Payer reclaims after deadline | [`ed17c741…2240`](https://stellar.expert/explorer/testnet/tx/ed17c741b4441608520e4be1f1f796d296b72734efc3a0f758bc91b4bbb42240) |

## Layout

- `orbitsplit/policy.py` — stroop-exact split math + budget policy (pure, tested offline)
- `orbitsplit/stellar_client.py` — Friendbot funding, atomic split tx, claimable-balance escrow, Horizon verification
- `orbitsplit/server.py` — the 402 paid API (stdlib HTTP, replay protection)
- `orbitsplit/cli.py` — `demo` and `serve` commands
- `tests/` — 13 offline unit tests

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
- **Replay store is a local JSON file** in `serve` mode; a multi-instance
  deployment needs shared storage.
- Built during the Stellar Hacks: Full Orbit window (Dec 14–29, 2026)
  with AI assistance; all on-chain claims above are verifiable from the
  transaction hashes.

## License

MIT — see [LICENSE](LICENSE).
