# Discovery note: NDR rescue pilot

## Users
| User | Needs |
|---|---|
| End customer (COD buyer; English, Hinglish, Hindi, Tamil) | Fix the delivery in a few short messages; be able to stop messages |
| NDR desk (40 people, Gurugram; lead Fatima) | See every conversation, take over the hard ones, not chase the easy ones |
| Ops head (Ritu) | RTO trend, rescues, cost per rescue (story needed above ₹10) |
| Brands | No promises made in their name; their tone and rules |
| Courier / TMS team (Karan) | Correct, single writes; no load or duplicate run entries |

## Today
Courier raises an NDR → desk calls from a spreadsheet → reaches about 35%, often after the shipment is already marked for return → outcome keyed in by hand. About 18% of COD orders fail first attempt; each RTO costs ₹150–200. Pilot-brand RTO rate is 31%.

## Pilot data (2,000 events)
| Reason | Count | What the agent does |
|---|---|---|
| Not reachable | 757 | New day and slot |
| Address issue | 462 | House/street, landmark, pincode (checked with TMS), then address update |
| Future delivery requested | 270 | New day and slot |
| Refused / "not ordered" | 266 | Ask once; new slot, or confirm and mark RTO. No arguing |
| COD not ready | 245 | New slot, or switch to prepaid (TMS sends the link) |

613 events have no preferred language; the opener is guessed from the city and switches to whatever the customer writes.

## Success metrics (4 weeks)
| Metric | Target | How measured | In the console now? |
|---|---|---|---|
| RTO rate, pilot brands | 31% → below 24% | TMS final shipment status, against a holdout group | No: needs delivery outcomes |
| Re-attempt success | above 70% | Delivered ÷ re-attempts booked, from TMS | No: same |
| Median time to resolve | under 2 h | NDR conversation start → final state | Yes |
| Reach within 30 min | 100% | NDR attempted_at → first message | No (timestamps stored) |
| Contacted, resolved, rescued %, ₹ per rescue | cost ≤ ₹10 | Agent data | Yes |

"Rescued" in the console means a re-attempt, address or prepaid write succeeded. It is **not** a delivery. Recommend holding out 10% of NDRs for the desk's current process, so an RTO change can be attributed.

## Scope
In: poll (plus webhook) intake, chat in four languages, one reminder then desk, five write-backs, STOP, takeover, per-brand tone/actions/languages.

Out: real WhatsApp delivery and template approval, voice calls, payment collection, refunds or discounts, prepaid-order NDRs (none in the data), courier app changes, per-user desk accounts.

## Rules decided
- Nothing is written without the customer's confirmation (STOP is the exception).
- One write of each kind per NDR. A change after booking goes to the desk.
- RTO never combines with a re-attempt, address or payment change.
- Re-attempts: today to +3 days IST, never Sunday.
- The model, if enabled, only labels a message. All customer text is from fixed templates. Address-like text is never sent; names and numbers are masked.

## Risks
| Risk | Mitigation / owner |
|---|---|
| TMS response shapes are undocumented | Defensive parsing; run the smoke script on day 1 |
| Write succeeds but response is lost | Deterministic Idempotency-Key, stored intent, same-body replay |
| 30 requests/min per key (each rescue uses 1–3) | Shared limiter, polling capped at half; ask Karan for a higher limit before scale |
| Webhook drops events | Poll is the source of truth |
| Rules miss free-form phrasing | LLM fallback, desk handoff after 3 misses; review real transcripts weekly |
| Chat links need a channel to reach the customer | WhatsApp Business onboarding, owner: Ritu; templates and opt-in needed |
| Same shipment already being worked by the desk | Takeover silences the agent; agree who owns which queue |
| Personal data and TMS keys in the database | Restrict access, set retention, encrypt at rest before real data |

## Questions for Dellivery
1. Should an address update also book a re-attempt, or does the TMS do that? (Today: address only.)
2. Should a prepaid switch also book a re-attempt? (Today: no.)
3. Does STOP apply across all brands? (Today: yes, per TMS account.)
4. What does the shipment status read once a re-attempt exists?
