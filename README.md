# incident-copilot

**How much AI does fixing an incident really need?** This project measures it.

When a shop running on Kubernetes breaks, the copilot finds the cause, shows its evidence and suggests one of three pre-approved fixes. A person approves. It then places real test orders to check that the fix worked, and puts things back if it did not.

> Draft. The rules-only half is built and tested. The AI half and the comparison are not built yet. `scripts/up.sh` and the CI workflow have not been run yet: the results come from a hand-built cluster with the same files.

![Approval page](docs/approval.png)

```mermaid
flowchart LR
  S[Shop] -->|test order every 10 s, errors, memory| C[Copilot]
  C --> K[kube-triage] --> R{Do the facts point<br/>to exactly one fix?}
  R -->|yes| P[Proposal with evidence]
  R -->|no| H[Call a person]
  P -->|approved| F[Fix] --> V{3 orders in a row?}
  V -->|yes| D[Done]
  V -->|no| U[Undo, call a person]
```

## Results so far

One full round in a local cluster, 2026-12-25. The drill script approves at once, so waiting for a person is not counted.

| Fault | Noticed after | Answer | Right? | Fixed and checked after approval | AI tokens |
|---|---|---|---|---|---|
| New release with a missing image | 41 s | Roll back | yes | 10 s | 0 |
| New release calls payment on the wrong port | 29 s | Roll back | yes | 10 s | 0 |
| New release with too little memory | 91 s | Roll back | yes | 10 s | 0 |
| Payment scaled to zero | 10 s | Scale up | yes | 13 s | 0 |
| Memory leak in the email service | 47 s | Restart (buys time) | yes | 10 s | 0 |
| Payment code itself fails | 28 s | None, calls a person | yes | n/a | 0 |

**Memory forecast, with nobody approving:**

- Fast leak: the warning came 43 seconds before the real crash.
- Slow leak: the copilot said "about 10 minutes". It had not crashed after more than 12. The estimate is too early for slow leaks and still needs work.

The rules were written with these six faults in mind, so this shows that the design works. It does not show how it does on faults it has never seen. That test comes next.

An early run got one wrong, and it was a dangerous one: it offered to roll back to the previous release, which was itself broken. The copilot now rolls back only to a version that ran without trouble for two minutes. A test covers it. A later run raised a false memory warning, because Kubernetes reports a stopped container for some minutes after a restart. That is fixed too.

## Why it is built this way

| Decision | Reason |
|---|---|
| Rules first | A missing image or a service scaled to zero needs no AI. It costs nothing and gives the same answer every time. |
| "I don't know" is an answer | If more than one cause fits, the copilot suggests nothing and calls a person. |
| Three fixes only: rollback, restart, scale up | There is no way to run a free-form command. Kubernetes permissions enforce it, and databases are left out. |
| The fix is tied to what was approved | If anyone changes the service after the proposal, the approval no longer counts. |
| The check is a real order | A pod can look healthy while customers cannot buy anything. |
| Memory forecast without AI | A straight line through recent usage in Prometheus. |

## Limits

- A restart after a memory leak only buys time. The leak stays.
- A sudden failure cannot be predicted. The forecast covers memory only.
- With GitOps, a rollback in the cluster is overwritten at the next sync. There the fix must be a commit.
- Incidents are kept in memory and are lost when the copilot restarts.

## Run it

```bash
bash scripts/up.sh
kubectl -n copilot port-forward svc/copilot 8090:80 &
export APPROVAL_CODE=$(kubectl -n copilot get secret copilot -o jsonpath='{.data.approval-code}' | base64 -d)
python tests/drill.py scaled-to-zero
```

The page with proposals is at http://localhost:8090.

## Credits

The shop is the [OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo). Pod diagnosis comes from [kube-triage](https://github.com/ashirKhan007/kube-triage). [Kubernaut](https://github.com/jordigilh/kubernaut) already covers the path from alert to approved fix; this project is about measuring how much of it needs AI.

Built with AI-assisted development.
