# OrbitSplit — run instructions for judges/agents

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m orbitsplit demo --evidence evidence.json
.venv/bin/python -m unittest discover -s tests -v
```

- Network: Stellar **testnet** only (Horizon + Friendbot). No env vars,
  no API keys, no secrets. Demo accounts are generated fresh each run.
- Expected demo output ends with:
  `demo OK: 402 -> atomic split -> verified; escrow claim; escrow reclaim`
- If Friendbot is slow, the demo retries funding with backoff; total
  runtime is roughly 1–2 minutes, mostly ledger closes plus a deliberate
  ~13s wait for the short escrow deadline to pass.
