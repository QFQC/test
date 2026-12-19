# Paper Trading Architecture — V1.1.0

## Status and boundary

This document defines the V1.1.0 implementation contract for an independent,
persistent paper-trading service. Existing backtest order/fill objects and
exported artifacts are historical simulation outputs; they are not a
long-running paper account. The paper-trading service must persist account
state and accept/query simulated orders independently of a backtest run.

Paper trading is simulation only. It must not load broker credentials, call a
broker SDK/API, access a real account, or expose a live-order mode. It must not
write to market-data tables.

## Domain model

Use separate persistent records with stable opaque identifiers:

- **PaperAccount**: account ID, display name, currency, initial cash, current
  cash, reserved cash, status, created/updated timestamps, and optimistic
  version. Account state is isolated by account ID.
- **PaperOrder**: order ID, account ID, client idempotency key, security code,
  side, order type, quantity, limit price where applicable, status, cumulative
  filled quantity, average fill price, cumulative fees, optional `expires_on`
  date, reject/cancel reason, submitted/updated timestamps, and version.
- **PaperFill**: immutable fill ID, order/account IDs, trade date/time,
  quantity, price, gross amount, commission, stamp duty, transfer fee,
  slippage estimate, and cash change. A fill is never updated or deleted.
- **PaperLedgerEntry**: immutable double-entry-style cash movement with
  account, event type, reference ID, signed amount, resulting balance,
  timestamp, and unique idempotency identity.
- **PaperPosition**: account/security aggregate with total quantity,
  sellable quantity, average cost, and version. It is a rebuildable projection
  of accepted paper fills, not the sole source of truth. Standalone paper
  accounts do not receive corporate-action adjustments in this release.

Account cash, reserved cash, fills, ledger entries, order state, and position
projection must be updated in one database transaction. A transaction must
either commit the entire fill/state transition or none of it.

## Lifecycle and correctness

- Supported order states: pending, partially_filled, filled, cancelled,
  rejected, expired. Terminal states cannot transition back to active states.
- A partial fill increments cumulative filled quantity and fees exactly once;
  cancellation releases only the unfilled reservation and preserves all fills.
- Reject/expiry releases reservation and cannot erase prior partial fills.
  A rejection is a terminal, explicit service/API transition; temporary missing
  or unverified market data must not silently reject an otherwise active order.
- An optional `expires_on` date is inclusive: the order remains eligible through
  that date and expires before execution on the next later trade date. `null`
  means good-till-cancelled. Expiry releases only the remaining buy-cash
  reservation; an expired sell order stops reserving sellable shares. Disabled
  accounts remain frozen with their reservations intact until resumed.
- Enforce 0 <= filled_quantity <= quantity; fill quantity must be positive;
  cumulative fills must never exceed order quantity.
- Buy orders reserve sufficient available cash, including a conservative fee
  estimate. Sell orders reserve only currently sellable shares. Reservation
  changes and order transitions must be atomic.
- Enforce A-share lot, price-limit, trading-calendar, suspension, T+1 and
  instrument-specific rules using the same validated rule services as the
  backtest engine. Do not use future data to determine order eligibility.
  Paper execution and expiry must fail closed when the CN trading-calendar
  record is missing or explicitly closed; a non-trading date cannot release
  reservations or advance an account execution watermark.
- Use integer share quantities and decimal-safe monetary arithmetic. Reject
  non-finite, negative, overflowed or inconsistent monetary inputs.
- Idempotency keys are unique per account. Repeating a create/cancel/fill
  request must return the prior outcome, not duplicate an order, fill or
  ledger movement.
- Use optimistic version checks or row-level locking for concurrent mutations.
  Concurrent duplicate fills and oversells must be impossible.
- Reconcile cash against ledger entries and positions against immutable paper
  fills. Any mismatch must fail closed and be observable. Corporate-action
  entitlements and dividend receivables are reconciled by the backtest
  `StrategyLedger`, not by standalone paper accounts.
- Persist a market-data/rule snapshot identity on each accepted order/fill so
  execution decisions can be reproduced.

## API contract

All business endpoints require the existing API-key authentication:

- POST /api/v1/paper/accounts — create a simulation account.
- GET /api/v1/paper/accounts and GET /api/v1/paper/accounts/{account_id} —
  list and inspect accounts.
- GET /api/v1/paper/accounts/{account_id}/positions — inspect positions.
- GET /api/v1/paper/accounts/{account_id}/ledger — paginated cash ledger.
- POST /api/v1/paper/accounts/{account_id}/orders — submit an idempotent
  simulated order with optional `expires_on` (ISO date, inclusive).
- GET /api/v1/paper/accounts/{account_id}/orders and
  GET /api/v1/paper/orders/{order_id} — query orders.
- POST /api/v1/paper/orders/{order_id}/cancel — cancel remaining quantity.
- POST /api/v1/paper/orders/{order_id}/reject — reject an active simulated
  order with a required reason, releasing only its remaining reservation.
- GET /api/v1/paper/orders/{order_id}/fills — query immutable fills.

No endpoint may accept a broker account, broker token, live flag or broker
routing parameter. Order execution must be driven by an explicitly selected
simulation market-data/execution service, never by an external broker.

## Persistence and migration

Add versioned schema migration for accounts, orders, fills, ledger entries and
position projections. Include foreign keys, unique account-scoped idempotency
constraints, status/quantity checks, and indexes for account/time and
order/fill lookup. Migrations must be additive and preserve existing backtest,
market-data, backup and restore records. Do not use ORM metadata table
creation as a production migration substitute.

## Delivery slices

1. Add schema migration, ORM models, constraints and isolated migration tests.
2. Add account/ledger/position services with transactional invariants and
   idempotency tests.
3. Reuse validated backtest execution/rule primitives through a paper-specific
   adapter; do not couple paper account state to a backtest run registry.
4. Add authenticated account/order/fill/ledger APIs and API security tests.
5. Add lifecycle, partial-fill, cancel, reject, expiry, T+1, concurrency and
   restart/reconciliation regression coverage. Corporate-action coverage is
   maintained in the backtest and multi-strategy ledger suites.
   Expiry is explicit and deterministic: orders remain valid through their
   configured date, then expire on the first later execution date; no implicit
   market-calendar date is guessed for orders without an expiry.
6. Freeze the integrated V1.1.0 feature set, then run the full Docker-based
   regression and acceptance suite. During active development, tests and CI
  remain intentionally unrun per the project workflow.

A schema or service slice is not acceptance of the complete paper-trading
feature. V1.1.0 is not functionally complete until the full API and lifecycle
are implemented and the consolidated acceptance gates pass.
