# Architecture

```mermaid
flowchart LR
  TMS[(Dellivery TMS)] -- poll / webhook --> S[server.py]
  C[Customer web chat] <--> S
  O[Ops console] <--> S
  S --> A[agent.py]
  A --> N[nlu.py rules]
  N -. unclear only .-> L[LLM classifier]
  A --> R[replies.py templates]
  A --> DB[(SQLite)]
  A --> T[tms.py client]
  T -- writes with Idempotency-Key --> TMS
```

## Conversation states
`open` → `confirm` → `done`. Other ends: `pending` (write outcome unknown), `handoff`, `human`, `closed` (abuse), `opted_out`.

## Data model
| Table | Holds |
|---|---|
| `conv` | One conversation: shipment, language, state, collected details |
| `event` | Timeline: messages, state changes, writes |
| `ledger` | One row per (tenant, NDR, action): body and `pending`/`done`/`failed` |
| `optout` | Hashed phone numbers that said STOP |
| `tenant` | TMS keys by hashed id |

## Write safety
1. The customer confirms (STOP needs no confirmation).
2. The intent is saved to the ledger before the call.
3. The Idempotency-Key is a hash of tenant, NDR, action and body, so retries reuse it.
4. If the outcome is unknown, a background job replays the same request.
5. A changed or conflicting request goes to the desk.

## Trade-offs
| Choice | Gain | Cost |
|---|---|---|
| Rules first, LLM only to classify | Cheap, testable; the model cannot promise anything | Weaker on unusual phrasing |
| Fixed reply templates | No invented refunds or discounts | Less natural chat |
| Standard library and SQLite | Nothing to install, easy to run | Single instance |
| In-process retry jobs | Simple | Needs an always-on server |
| Address text never sent to the LLM | Protects personal data | Addresses rely on parsing rules |

## Next
Real WhatsApp channel, persistent database, signed webhooks, delivery-outcome tracking for real RTO impact.
