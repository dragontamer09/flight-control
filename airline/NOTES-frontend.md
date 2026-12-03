# Front end notes

- Kept a plain, responsive page with search, hold, booking and lookup in order; the hold expiry is visible because holds last one minute.
- Keep a booking idempotency key for retries with the same request, and generate a new key when its contents change.
