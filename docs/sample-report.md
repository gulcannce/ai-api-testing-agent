# API test report: Bookstore Demo API

Target: `in-process app (http://testserver)` · 61 cases in 1.3 s · analysis: rule-based

| Result | Cases |
|---|---:|
| ✅ Passed | 52 |
| ❌ Failed | 9 |
| ⏭️ Skipped | 0 |
| **Defects found** | **3** |

## Defects

### 1. 🟧 GET /books/{book_id} returns [500] instead of a client error

**Severity:** high · **Endpoint:** `GET /books/{book_id}` · **Symptom:** `server-error-5xx` · **Confidence:** 80% · **Failing cases:** 2

**Observed:** 2 request(s) produced a server error; expected [404].

**Probable cause:** A lookup of a missing resource raises an exception (e.g. KeyError / NoResultFound) that is not translated into 404, so the framework returns 500.

**Suggested fix:** Check for the missing resource explicitly and raise a 404 (or map the exception to 404 in an error handler); never let lookups fail with 500.

<details><summary>Evidence</summary>

- getBook-negative-book-id-not-found: expected 404, got 500
- getBook-boundary-book-id-min-minus-1: expected 404 or 422, got 500

</details>

### 2. 🟧 POST /orders accepts input the contract forbids on quantity

**Severity:** high · **Endpoint:** `POST /orders` · **Symptom:** `accepted-invalid-input` · **Confidence:** 85% · **Failing cases:** 4

**Observed:** 4 invalid request(s) were accepted with [201] instead of a 4xx.

**Probable cause:** Request validation does not enforce the constraints declared in the OpenAPI contract on quantity (e.g. minimum/maximum or length limits missing from the request model), so out-of-range values reach business logic.

**Suggested fix:** Add the contract's constraints to the request model or validator and return 422/400 for violations; add these cases as regression tests.

<details><summary>Evidence</summary>

- createOrder-boundary-quantity-min-minus-1: expected 422, got 201; quantity: 0 is less than the minimum of 1
- createOrder-boundary-quantity-max-plus-1: expected 422, got 201; quantity: 11 is greater than the maximum of 10
- createOrder-fuzz-quantity-int-overflow: expected 404 or 422, got 201; quantity: 9223372036854775808 is greater than the maximum of 10
- createOrder-fuzz-quantity-negative: expected 404 or 422, got 201; quantity: -1 is less than the minimum of 1; total: -32.5 is less than the minimum of 0

</details>

### 3. 🟨 GET /books/search exceeds its 500 ms latency budget

**Severity:** medium · **Endpoint:** `GET /books/search` · **Symptom:** `slow-response` · **Confidence:** 65% · **Failing cases:** 3

**Observed:** 3 request(s) were slow: median 1203 ms, max 1204 ms (limit 500 ms).

**Probable cause:** Latency is consistently above budget regardless of input, which points to a fixed cost in the handler such as an unindexed scan, a blocking call or an artificial delay, rather than payload size.

**Suggested fix:** Profile the handler; add an index or cache for the query and remove blocking calls from the request path.

<details><summary>Evidence</summary>

- searchBooks-positive-happy-path: 1204 ms (limit 500 ms)
- searchBooks-boundary-q-min-length: 1203 ms (limit 500 ms)
- searchBooks-boundary-q-max-length: 1203 ms (limit 500 ms)

</details>

## Coverage by endpoint

| Endpoint | positive | negative | auth | boundary | fuzz |
|---|---|---|---|---|---|
| `GET /health` | ✅ 1/1 | — | — | — | — |
| `GET /books` | ✅ 1/1 | — | ✅ 2/2 | ✅ 4/4 | — |
| `GET /books/search` | ❌ 0/1 | ✅ 1/1 | ✅ 2/2 | ❌ 2/4 | — |
| `GET /books/{book_id}` | ✅ 1/1 | ❌ 1/2 | ✅ 2/2 | ❌ 1/2 | — |
| `DELETE /books/{book_id}` | ✅ 1/1 | ✅ 2/2 | ✅ 3/3 | ✅ 1/1 | — |
| `POST /orders` | ✅ 1/1 | ✅ 7/7 | ✅ 2/2 | ❌ 8/10 | ❌ 9/11 |

## Failed cases

#### `searchBooks-positive-happy-path`

GET /books/search succeeds with a valid request — The documented happy path must work and match the response schema.

- **latency:** 1204 ms (limit 500 ms)

```http
GET http://testserver/books/search?q=code

HTTP 200 (1204 ms)
[{"id": 1, "title": "Clean Code", "author": "Robert C. Martin", "price": 32.5, "stock": 12}]
```

#### `searchBooks-boundary-q-min-length`

q at min-length ('co') — Off-by-one errors live exactly at documented limits.

- **latency:** 1203 ms (limit 500 ms)

```http
GET http://testserver/books/search?q=co

HTTP 200 (1203 ms)
[{"id": 1, "title": "Clean Code", "author": "Robert C. Martin", "price": 32.5, "stock": 12}]
```

#### `searchBooks-boundary-q-max-length`

q at max-length ('codecodecodecodecodecodecodecodecodecod) — Off-by-one errors live exactly at documented limits.

- **latency:** 1203 ms (limit 500 ms)

```http
GET http://testserver/books/search?q=codecodecodecodecodecodecodecodecodecodecodecodeco

HTTP 200 (1203 ms)
[]
```

#### `getBook-negative-book-id-not-found`

Unknown book_id returns 404 — Lookups of missing resources must return 404, not 500 or 200.

- **status:** expected 404, got 500

```http
GET http://testserver/books/999999

HTTP 500 (1 ms)
{"detail": "Internal Server Error"}
```

#### `getBook-boundary-book-id-min-minus-1`

book_id at min-minus-1 (0) — Off-by-one errors live exactly at documented limits.

- **status:** expected 404 or 422, got 500

```http
GET http://testserver/books/0

HTTP 500 (1 ms)
{"detail": "Internal Server Error"}
```

#### `createOrder-boundary-quantity-min-minus-1`

quantity at min-minus-1 (0) — Off-by-one errors live exactly at documented limits.

- **status:** expected 422, got 201
- **schema:** quantity: 0 is less than the minimum of 1

```http
POST http://testserver/orders
{"book_id": 1, "quantity": 0, "coupon": "WELCOME10"}

HTTP 201 (5 ms)
{"id": 2, "book_id": 1, "quantity": 0, "total": 0.0, "status": "created"}
```

#### `createOrder-boundary-quantity-max-plus-1`

quantity at max-plus-1 (11) — Off-by-one errors live exactly at documented limits.

- **status:** expected 422, got 201
- **schema:** quantity: 11 is greater than the maximum of 10

```http
POST http://testserver/orders
{"book_id": 1, "quantity": 11, "coupon": "WELCOME10"}

HTTP 201 (6 ms)
{"id": 5, "book_id": 1, "quantity": 11, "total": 357.5, "status": "created"}
```

#### `createOrder-fuzz-quantity-int-overflow`

quantity = 2^63 (integer overflow) — Values beyond 64-bit range break storage and arithmetic.

- **status:** expected 404 or 422, got 201
- **schema:** quantity: 9223372036854775808 is greater than the maximum of 10

```http
POST http://testserver/orders
{"book_id": 1, "quantity": 9223372036854775808, "coupon": "WELCOME10"}

HTTP 201 (5 ms)
{"id": 9, "book_id": 1, "quantity": 9223372036854775808, "total": 2.997595911977802e+20, "status": "created"}
```

#### `createOrder-fuzz-quantity-negative`

quantity = -1 — Negative quantities and ids are a classic business-logic hole.

- **status:** expected 404 or 422, got 201
- **schema:** quantity: -1 is less than the minimum of 1; total: -32.5 is less than the minimum of 0

```http
POST http://testserver/orders
{"book_id": 1, "quantity": -1, "coupon": "WELCOME10"}

HTTP 201 (5 ms)
{"id": 11, "book_id": 1, "quantity": -1, "total": -32.5, "status": "created"}
```

## All cases

| | Case | Category | Expected | Got | Time |
|---|---|---|---|---|---:|
| ✅ | `health-positive-happy-path` | positive | 200 | 200 | 12 ms |
| ✅ | `listBooks-positive-happy-path` | positive | 200 | 200 | 5 ms |
| ✅ | `listBooks-auth-no-token` | auth | 401 | 401 | 1 ms |
| ✅ | `listBooks-auth-invalid-token` | auth | 401 | 401 | 2 ms |
| ✅ | `listBooks-boundary-limit-min-minus-1` | boundary | 422 | 422 | 2 ms |
| ✅ | `listBooks-boundary-limit-min` | boundary | 200 | 200 | 4 ms |
| ✅ | `listBooks-boundary-limit-max` | boundary | 200 | 200 | 4 ms |
| ✅ | `listBooks-boundary-limit-max-plus-1` | boundary | 422 | 422 | 1 ms |
| ❌ | `searchBooks-positive-happy-path` | positive | 200 | 200 | 1204 ms |
| ✅ | `searchBooks-auth-no-token` | auth | 401 | 401 | 1 ms |
| ✅ | `searchBooks-auth-invalid-token` | auth | 401 | 401 | 1 ms |
| ✅ | `searchBooks-negative-missing-q` | negative | 422 | 422 | 1 ms |
| ✅ | `searchBooks-boundary-q-min-length-minus-1` | boundary | 422 | 422 | 1 ms |
| ❌ | `searchBooks-boundary-q-min-length` | boundary | 200 | 200 | 1203 ms |
| ❌ | `searchBooks-boundary-q-max-length` | boundary | 200 | 200 | 1203 ms |
| ✅ | `searchBooks-boundary-q-max-length-plus-1` | boundary | 422 | 422 | 1 ms |
| ✅ | `getBook-positive-happy-path` | positive | 200 | 200 | 2 ms |
| ✅ | `getBook-auth-no-token` | auth | 401 | 401 | 0 ms |
| ✅ | `getBook-auth-invalid-token` | auth | 401 | 401 | 0 ms |
| ❌ | `getBook-negative-book-id-not-found` | negative | 404 | 500 | 1 ms |
| ✅ | `getBook-negative-book-id-wrong-type` | negative | 422 | 422 | 0 ms |
| ❌ | `getBook-boundary-book-id-min-minus-1` | boundary | 404, 422 | 500 | 1 ms |
| ✅ | `getBook-boundary-book-id-min` | boundary | 200 | 200 | 1 ms |
| ✅ | `deleteBook-positive-happy-path` | positive | 204 | 204 | 4 ms |
| ✅ | `deleteBook-auth-no-token` | auth | 401 | 401 | 2 ms |
| ✅ | `deleteBook-auth-invalid-token` | auth | 401 | 401 | 2 ms |
| ✅ | `deleteBook-auth-insufficient-role` | auth | 403 | 403 | 4 ms |
| ✅ | `deleteBook-negative-book-id-not-found` | negative | 404 | 404 | 3 ms |
| ✅ | `deleteBook-negative-book-id-wrong-type` | negative | 400, 422 | 422 | 2 ms |
| ✅ | `deleteBook-boundary-book-id-min-minus-1` | boundary | 400, 404, 422 | 404 | 2 ms |
| ✅ | `createOrder-positive-happy-path` | positive | 201 | 201 | 16 ms |
| ✅ | `createOrder-auth-no-token` | auth | 401 | 401 | 6 ms |
| ✅ | `createOrder-auth-invalid-token` | auth | 401 | 401 | 8 ms |
| ✅ | `createOrder-negative-empty-body` | negative | 422 | 422 | 5 ms |
| ✅ | `createOrder-negative-missing-book-id` | negative | 422 | 422 | 3 ms |
| ✅ | `createOrder-negative-missing-quantity` | negative | 422 | 422 | 4 ms |
| ✅ | `createOrder-negative-book-id-wrong-type` | negative | 422 | 422 | 3 ms |
| ✅ | `createOrder-negative-quantity-wrong-type` | negative | 422 | 422 | 3 ms |
| ✅ | `createOrder-negative-coupon-wrong-type` | negative | 422 | 422 | 2 ms |
| ✅ | `createOrder-negative-unknown-field` | negative | 422 | 422 | 3 ms |
| ✅ | `createOrder-boundary-book-id-min-minus-1` | boundary | 422 | 422 | 3 ms |
| ✅ | `createOrder-boundary-book-id-min` | boundary | 201 | 201 | 6 ms |
| ❌ | `createOrder-boundary-quantity-min-minus-1` | boundary | 422 | 201 | 5 ms |
| ✅ | `createOrder-boundary-quantity-min` | boundary | 201 | 201 | 5 ms |
| ✅ | `createOrder-boundary-quantity-max` | boundary | 201 | 201 | 6 ms |
| ❌ | `createOrder-boundary-quantity-max-plus-1` | boundary | 422 | 201 | 6 ms |
| ✅ | `createOrder-boundary-coupon-min-length-minus-1` | boundary | 422 | 422 | 2 ms |
| ✅ | `createOrder-boundary-coupon-min-length` | boundary | 201 | 201 | 8 ms |
| ✅ | `createOrder-boundary-coupon-max-length` | boundary | 201 | 201 | 6 ms |
| ✅ | `createOrder-boundary-coupon-max-length-plus-1` | boundary | 422 | 422 | 3 ms |
| ✅ | `createOrder-fuzz-array-body` | fuzz | 404, 422 | 422 | 2 ms |
| ✅ | `createOrder-fuzz-string-body` | fuzz | 404, 422 | 422 | 2 ms |
| ✅ | `createOrder-fuzz-empty-object` | fuzz | 404, 422 | 422 | 3 ms |
| ✅ | `createOrder-fuzz-book-id-int-overflow` | fuzz | 201, 404, 422 | 404 | 4 ms |
| ✅ | `createOrder-fuzz-book-id-negative` | fuzz | 404, 422 | 422 | 3 ms |
| ❌ | `createOrder-fuzz-quantity-int-overflow` | fuzz | 404, 422 | 201 | 5 ms |
| ❌ | `createOrder-fuzz-quantity-negative` | fuzz | 404, 422 | 201 | 5 ms |
| ✅ | `createOrder-fuzz-coupon-sql-injection` | fuzz | 201, 404, 422 | 201 | 4 ms |
| ✅ | `createOrder-fuzz-coupon-script-tag` | fuzz | 404, 422 | 422 | 2 ms |
| ✅ | `createOrder-fuzz-coupon-unicode` | fuzz | 404, 422 | 422 | 3 ms |
| ✅ | `createOrder-fuzz-coupon-10k-chars` | fuzz | 404, 422 | 422 | 2 ms |
