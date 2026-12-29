# LibreOffice integration

The [live API reference](https://api.assinafy.com.br/v1/docs) and its
[OpenAPI document](https://api.assinafy.com.br/v1/docs/openapi.json) define the
wire contract. The extension bundles the published Assinafy Python SDK 2.12.0.
Every SDK resource method includes request and response documentation in its
docstring; the complete SDK reference is in the
[official repository](https://github.com/assinafy/python-sdk/tree/v2.12.0).

## Runtime and boundaries

LibreOffice 26.8+ supplies Python 3.11+ and PyUNO. Keep the 3.11 syntax baseline
for the embedded interpreter. Python has annual stable releases and five years
of support rather than an LTS edition; see the
[Python support table](https://devguide.python.org/versions/).

`assinafy_addon.py` registers four native commands. `ui.py` owns UNO, PDF
export, preview, native confirmations and the password container. `workflow.py`
uses the SDK for account, contact, document and assignment operations. `oauth.py`
implements the public application's PKCE callback and token rotation.
`contracts.py` defines native contract fields and parses form input.
`workflow.py` calls the SDK's `client.contracts` resource for all six CLM
operations, using the same authenticated client, TLS policy and workspace.
Only `Workflow.contract()` converts `404/NoContractTerms` to `None`; other
errors propagate. Explicit nulls and unknown response fields are preserved.
`validation.py` shares CPF/CNPJ checks between signer and contract forms.

Network operations run in a worker. Document access, credential storage and
dialogs run on the office thread through `App.on_main()`. One office process
owns its profile. Tests use an isolated profile.

### Native command flow

The protocol handler accepts only these four commands. Dialog cancellation
returns control to LibreOffice without invoking the next operation.

| Command | Native operations | Workflow and result |
| --- | --- | --- |
| `Settings` | `settings` opens the browser or disconnects. `load_tokens` and `save_tokens` use the password container. | `OAuth.connect` exchanges the callback. `account_info` selects the workspace. `OAuth.disconnect` revokes the grant. |
| `Send` | `active_document`, `compose` and `recipient_dialog` collect local input. `send_flow` exports and calls `preview`. | `prepare` uploads after approval and returns document ID, filename, PDF SHA-256 and `estimate`. A second approval calls `send`, which resolves contacts and returns the assignment. |
| `History` | `history` searches with `list_documents`. `document_details` refreshes with `document`. | `signer_capacities` and `notification_history` read the selected signer's roles and deliveries. `resend` first returns the signer and estimate, then the confirmed resend result. `download` returns bytes. `delete` records successful deletion. Resume calls `compose` with the existing ID. |
| `Contracts` | `history(contracts=True)` searches with `list_contracts`. `contract_details` reads terms and the related family. | `contract_editor` collects only changes for `update_contract`. Link and unlink use the same operation. `renew_contract` and `terminate_contract` return the updated root. |

`App.busy` runs network calls in a worker while the dialog is open.
`Workflow.call` checks scopes and uses the selected account for SDK requests.
`App.record` writes only local document ID, environment and operation status
to the profile's private `assinafy/history.json` file. A failure to write it
never blocks or changes an operation. The recent-document
list comes from the API. A failed operation with a known document ID shows
that ID for recovery. `send_flow` returns one of the following local results.

- `{"status":"cancelled"}` before upload
- `{"status":"prepared","document_id":"document-id"}` after upload without submission
- `{"status":"sent","document_id":"document-id","assignment_id":"assignment-id"}` after creation

The remaining helpers are local operations and make no API requests.

| Module | Local inputs and results |
| --- | --- |
| `assinafy_addon` | `command_of` extracts a protocol command. `ProtocolHandler` advertises, enables and dispatches registered commands for the invoking frame. |
| `config` | `load_config` reads public deployment JSON or uses the built-in defaults. `Config.validate` checks the public ID and return URL. `write_private` atomically replaces profile history with owner-only permissions. |
| `oauth` | `challenge` derives the S256 challenge. `decode_tokens` reads the password container's JSON object and treats an unreadable one as disconnected. `usable` reserves 60 seconds for expiry. `require` returns the scoped access token. `close` releases the HTTP client. |
| `ui` | `application` shares one `App` per process. `run` guards against nested dispatch. `service` and `prop` construct UNO services and properties. `Dialog` captures field values before disposal. `Action`, `Shown`, `Callback` and `post` deliver events. `box` defaults to No for questions. `error` adds a known document ID. `role_names` translates capacity codes. `base_name` drops a file extension. `Dialog.submit` validates before closing, so invalid input or a missing connection keeps the form. |
| `workflow` | `validate_request`, `Recipient.validate`, `validate_pdf`, `validate_cost` and `require_id` reject invalid inputs. `can_resume` tests upload state. `Recipient.channel`, `pricing`, `contact_changes` and `assignment_rows` produce the values below. `SendOptions` holds the creation options. `Workflow.create` repeats a lost creation under its key. `error_message` translates failures. |
| `contracts` and `validation` | `parse_term` converts native text to a typed term or null. `auto_renews` reads the flag even when an amendment returns it as text. `contract_timestamp` requires the edited object's timestamp. `validate_taxpayer_id` checks CPF and CNPJ digits. |

## Connection

The production public client and registered HTTPS callback are supplied in
`Config` and embedded in `deployment.json` when packaging. There is no client
secret. The extension requests `documents:read documents:write offline_access`.

1. Discover `https://auth.assinafy.com.br/.well-known/oauth-authorization-server`.
   Check the issuer and authorization, token and revocation endpoints. Require
   `code_challenge_methods_supported` to contain `S256` and
   `token_endpoint_auth_methods_supported` to contain `none` in JSON arrays.
2. Bind an ephemeral IPv4 loopback port. Generate a new verifier and random
   state for each attempt; the state also identifies the loopback port.
3. Open `https://auth.assinafy.com.br/oauth/authorize` with these parameters:

   ```text
   response_type=code
   client_id=PUBLIC_CLIENT_ID
   redirect_uri=REGISTERED_HTTPS_CALLBACK
   scope=documents:read documents:write offline_access
   state=RANDOM_STATE.PORT
   code_challenge=BASE64URL_SHA256_VERIFIER
   code_challenge_method=S256
   resource=https://api.assinafy.com.br
   ```

4. `web/oauth-callback.js`, deployed on the registered HTTPS page, clears the
   browser's query history, validates issuer/state shape and forwards only
   `code`, `state`, `iss` or `error` to `/callback` on `127.0.0.1`. The loopback
   handler checks the exact state, issuer, Host, path, single-valued parameters
   and mutually exclusive code/error before accepting the callback.
5. Exchange the code with a form-encoded `POST /v1/oauth/token`:

   ```text
   grant_type=authorization_code
   client_id=PUBLIC_CLIENT_ID
   resource=https://api.assinafy.com.br
   code=ONE_TIME_CODE
   redirect_uri=REGISTERED_HTTPS_CALLBACK
   code_verifier=VERIFIER
   ```

   The response is plain JSON, without the resource envelope:

   ```json
   {
     "access_token": "ACCESS_TOKEN",
     "token_type": "Bearer",
     "expires_in": 3600,
     "scope": "documents:read documents:write",
     "refresh_token": "REFRESH_TOKEN"
   }
   ```

6. Persist tokens before use. `offline_access` does not appear in the returned
   scope. An ID token is neither requested nor used. A custom LibreOffice
   master password permits persistent storage; otherwise storage is in memory.
7. `accounts.list()` selects the single workspace authorized by the connection.
   Subsequent SDK clients send `Authorization: Bearer ACCESS_TOKEN`.

Each successful refresh returns a new refresh token valid for 30 days.
A process-wide lock serializes refresh and revocation. Read saved tokens
under the lock even when the cached access token has time left. A second
holder must observe a rotation or disconnect. Check the scope of the exact
token used by each client. Clear the stored token before sending it, and
save the replacement before using it.
Discovery failures preserve the old token. Once exchange starts, only
DNS, connection, TLS-handshake or proxy-tunnel failures preserve it. A timeout, malformed response, missing replacement or `invalid_grant`
requires reconnection. Token requests never retry automatically.

Refresh uses the same token endpoint, form encoding and response fields as the code exchange.

```text
grant_type=refresh_token
client_id=PUBLIC_CLIENT_ID
refresh_token=CURRENT_REFRESH_TOKEN
resource=https://api.assinafy.com.br
```

Disconnect sends a form to `POST /v1/oauth/revoke`.

```text
client_id=PUBLIC_CLIENT_ID
token=CURRENT_REFRESH_OR_ACCESS_TOKEN
```

Prefer the refresh token to revoke the entire grant. The API returns HTTP 200
even for an already revoked token. No response body is required. The extension
clears local tokens on 200 or client authentication failure (401). Other
failures keep the connection for another disconnect attempt.
HTTPS clients verify certificates and require TLS 1.2 or newer.
Redirects never receive tokens.

## SDK calls used by the extension

Paths below are relative to `https://api.assinafy.com.br/v1`.
Resource JSON responses have the wire shape
`{"status":200,"message":"","data":VALUE}`. The SDK unwraps `data`;
paginated lists become `{"data":[...],"meta":{...}}` using response headers.
Errors raise `ApiError`. Use its `code` and `errors` fields for recovery.
A field error can include the following details.

```json
{
  "status": 400,
  "message": "Invalid request",
  "data": null,
  "errors": [{"field": "value", "code": "Invalid", "message": "Invalid value"}]
}
```

A conflict such as
`{"status":409,"code":"ContractChanged","message":"Contract changed","data":null}`
requires a new read. For 403, reconnect on `InsufficientScope`, check the plan
on `PlanRestricted` and reduce the signer count on `FreePlanSignerLimit`.
On 429, wait for the number of seconds in `Retry-After` before trying again.
`FreePlanEmailLimit` means the free plan's daily invitations are used up; the
document is kept and can be resumed. `FreePlanEmailLimitExceeded` means one send
is larger than the whole daily limit, so reduce its signers instead of waiting.
A 400 without `errors` shows the API's own `message`.

### Recovering a lost creation

Document upload, signer creation and assignment creation send a new
`Idempotency-Key` for each operation. When the network fails before a response
arrives, `Workflow.create` repeats the request once with the same key. The API
returns what the first request created and neither creates nor charges again.

```text
POST /v1/documents/{documentId}/assignments
Idempotency-Key: 0f8fad5bd9cb469fa16570867728950e
```

`409/IdempotencyKeyInUse` means the first request is still running, so read the
document before trying again. HTTP refusals are never repeated. The key is
honored only when the token also has `documents:read`, which the extension
always requires. Updates, contract writes, resends and deletions are never
repeated.

| SDK method | Request | SDK return |
| --- | --- | --- |
| `accounts.list()` | `GET /accounts`; no body | List of Account objects; exactly one required for OAuth. |
| `documents.list(params)` | `GET /accounts/{accountId}/documents?page=1&per-page=20&search=TERM&sort=-updated_at`; no body | `{"data":[Document],"meta":{"current_page":1,"per_page":20,"total":1,"last_page":1}}`. |
| `documents.get(id, expand="envelope")` | `GET /documents/{id}?expand=envelope` with no body | Document including assignment, signers and the envelope name and ID when present. |
| `documents.signer_capacities(id)` | `GET /documents/{id}/signer-capacities` with no body | Ordered array of `{"signer_id":"signer-id","sign_as":"Witness"}`, or `[]` before assignment. |
| `documents.notification_history(id)` | `GET /documents/{id}/notification-history` with no body | Array of signer histories with delivery and opening times, or `[]` before assignment. |
| `documents.upload(source, idempotency_key=...)` | `POST /accounts/{accountId}/documents`; multipart `file` containing PDF bytes and filename | Document; its ID is saved immediately. |
| `documents.wait_until_ready(id, timeout=90, poll_interval=2)` | Repeated document GET requests | Document when processing finishes; raises on terminal failure or timeout. |
| `assignments.estimate_cost(id, payload)` | `POST /documents/{id}/assignments/estimate-cost`; pricing JSON below | CostEstimate below; creates no invitation. |
| `signers.find_by_email(email)` | Paged `GET /accounts/{accountId}/signers?search=EMAIL&per-page=50&page=1`; no body | Exact case-insensitive Signer match, or `None`. |
| `signers.create(payload, idempotency_key=...)` | `POST /accounts/{accountId}/signers`; contact JSON below | Signer below. |
| `signers.update(id, payload)` | `PUT /accounts/{accountId}/signers/{id}`; only missing `government_id` and/or `whatsapp_phone_number` | Updated Signer. Existing conflicting details stop the send. |
| `assignments.create(id, payload, idempotency_key=...)` | `POST /documents/{id}/assignments`; assignment JSON below | Assignment below; sends invitations and can consume credits. |
| `assignments.estimate_resend_cost(doc, assignment, signer)` | `POST /documents/{doc}/assignments/{assignment}/signers/{signer}/estimate-resend-cost`; no body | ResendCostEstimate below. |
| `assignments.resend_notification(doc, assignment, signer)` | `PUT /documents/{doc}/assignments/{assignment}/signers/{signer}/resend`; no body | `{"is_sent":true,"document_id":"document-id","signer_id":"signer-id"}`. Uses the assignment's existing channel. |
| `documents.download(id, artifact)` | `GET /documents/{id}/download/{artifact}`; no body | Raw bytes: PDF, or ZIP for `bundle`. |
| `documents.statuses()` | `GET /documents/statuses`; no body | List of `{"code":"metadata_ready","deletable":true}`. |
| `documents.delete(id, unassigned_only=...)` | `DELETE /documents/{id}?unassigned_only=true` for unsent uploads, `false` for a confirmed assignment. No body. | Wire `data: []`, SDK `None`. Requires a deletable status. |

The complete resource schemas, including optional fields, are published under
Account, Document, Assignment, AssignmentSigner, Signer and CostEstimate in
the live OpenAPI document. The extension preserves SDK response objects.

An Account response contains:

```json
{
  "resource": "account",
  "id": "account-id",
  "name": "Example workspace",
  "primary_color": null,
  "secondary_color": null,
  "notification_sender_type": "User",
  "roles": ["owner"],
  "is_delete_allowed": true,
  "created_at": "2026-10-01T12:00:00Z"
}
```

### Contact and document payloads

The upload source passed to the SDK is
`{"buffer": pdf_bytes, "file_name": "contract.pdf"}`; the SDK creates the
multipart body. Uploads are limited to 25 MiB and 2,000 pages. The native PDF
preview checks pages before upload.

Contact creation sends a full name and email, plus the nonempty identity and
phone fields entered by the user:

```json
{
  "full_name": "Example Signer",
  "email": "signer@example.invalid",
  "whatsapp_phone_number": "+15555550100",
  "government_id": "10000098744"
}
```

The contact values illustrate the request format. Use the actual signer's
details with their permission. The API returns a Signer object.

```json
{
  "resource": "signer",
  "id": "signer-id",
  "full_name": "Example Signer",
  "email": "signer@example.invalid",
  "whatsapp_phone_number": "+15555550100",
  "government_id": "10000098744",
  "has_accepted_terms": false,
  "language": "pt-BR"
}
```

A contact update can send just `{"whatsapp_phone_number":"+15555550100"}`.
Creation and update return the same Signer shape. Check the returned name,
email, normalized identity and phone against the confirmed values before
creating the assignment. An update must retain the contact ID. If this check
fails, the contact may have been saved but no assignment is submitted.

A single-document read with envelope expansion returns the following shape.

```json
{
  "resource": "document",
  "id": "document-id",
  "account_id": "account-id",
  "template_id": null,
  "team_id": null,
  "envelope": null,
  "has_contract": false,
  "verification_code": null,
  "verification_url": null,
  "name": "contract.pdf",
  "status": "metadata_ready",
  "artifacts": {"original": "https://api.assinafy.com.br/v1/documents/document-id/download/original"},
  "is_closed": false,
  "signing_url": "https://api.assinafy.com.br/v1/sign/document-id",
  "decline_reason": null,
  "declined_by": null,
  "tags": [],
  "assignment": null,
  "pages": [],
  "created_at": "2026-10-01T12:00:00Z",
  "updated_at": "2026-10-01T12:00:00Z"
}
```

Upload omits `assignment` and `envelope`. A single authenticated read must
match the selected document ID and workspace, and include `assignment`.
Only explicit null on an open `uploaded`, `metadata_processing` or
`metadata_ready` document enables resume. A document inside an envelope
returns `"envelope":{"id":"envelope-id","name":"Example envelope"}` on
the expanded read. An absent `has_contract` is unknown. A processed page
has the shape `{"id":"page-id","number":1,"width":1275,"height":1651,"download_url":"PAGE_URL"}`.
An assignment populates `assignment`. Downloads
use the SDK's authenticated download endpoint rather than following returned
artifact URLs. Workspace ownership is checked before document operations.

### Verification, pricing and invitations

| Verification | Notification | Additional requirement |
| --- | --- | --- |
| `Email` | `Email` | Email address. |
| `Whatsapp` | `Whatsapp` | E.164 phone and paid plan. |
| `DigitalCertificate` | `Email` or `Whatsapp` | CPF/CNPJ, enabled account feature, signer alone in its step. |
| `IdDocumentFaceMatchBasic` | `Email` or `Whatsapp` | Valid CPF and enabled identity verification feature. |

The extension uses virtual assignments. Steps start at 1 and are contiguous;
signers sharing a step work in parallel. Every signer has exactly one
notification channel. A WhatsApp notification always requires a phone.
Use the same step numbers for the estimate and creation. A signer with a
confirmed account email can complete Email verification through that session.
Use the signed status or `signer_signed_document` event to track completion.

Pricing request:

```json
{
  "method": "virtual",
  "signers": [{"step": 1, "verification_method": "Whatsapp", "notification_methods": ["Whatsapp"]}]
}
```

Here the CostEstimate blocks the send because the credit balance is too low.

```json
{
  "documents": 1,
  "credits": 0.45,
  "needs_extra_document": false,
  "extra_document_cost": 0,
  "total_credits": 0.45,
  "breakdown": [{"code": "NotificationWhatsapp", "name": "Whatsapp Notification", "quantity": 1, "unit_cost": 0.45, "cost": 0.45}],
  "document_balance": 10,
  "credit_balance": 0,
  "has_sufficient_resources": false,
  "blocking_reason": "InsufficientCredits",
  "message": "Insufficient credits"
}
```

Treat the returned balance and breakdown as authoritative. An estimate does
not reserve credits or enable a plan feature. The create endpoint revalidates
both. A false `has_sufficient_resources` stops invitation creation.
Require a finite, nonnegative `total_credits` before confirmation. The
`credits` subtotal excludes any extra document charge. The confirmed
`total_credits` always becomes `max_total_credits`, including zero.

After funding the workspace, request another estimate. A successful estimate
can return `blocking_reason: null` and `message: null`. If it reports
`has_sufficient_resources: true` and the user confirms a new total of 0.45,
send the following assignment.

```json
{
  "method": "virtual",
  "signers": [{"id": "signer-id", "step": 1, "verification_method": "Whatsapp", "notification_methods": ["Whatsapp"]}],
  "message": "Please sign the document.",
  "max_total_credits": 0.45,
  "expires_at": "2030-12-31T23:59:00Z"
}
```

`expires_at` is omitted when unset; otherwise it must be an RFC 3339 timestamp
at least one hour in the future and at most `2106-02-07T06:28:15Z` after
applying the offset. The extension accepts 1–100 signers and a message up
to 2,000 characters. Every delivery and signing option starts off. An assignment can
succeed even when delivery fails. The following example shows a successful
request for a WhatsApp invitation.

```json
{
  "resource": "assignment",
  "id": "assignment-id",
  "document_id": "document-id",
  "created_at": "2026-10-01T12:00:00Z",
  "sender_email": "sender@example.invalid",
  "method": "virtual",
  "expires_at": "2030-12-31T23:59:00Z",
  "message": "Please sign the document.",
  "signers": [{
    "resource": "signer",
    "id": "signer-id",
    "full_name": "Example Signer",
    "email": "signer@example.invalid",
    "whatsapp_phone_number": "+15555550100",
    "government_id": null,
    "has_accepted_terms": false,
    "language": "pt-BR",
    "verification_method": "Whatsapp",
    "notification_methods": ["Whatsapp"],
    "step": 1,
    "notified": true,
    "completed": false,
    "notification_history": [{
      "event": "signature_request",
      "status": "sent",
      "error_message": null,
      "sent_at": "2026-10-01T12:00:00Z",
      "failed_at": null
    }]
  }],
  "copy_receivers": [],
  "items": [{
    "id": "item-id", "page": null,
    "signer": {"id": "signer-id", "full_name": "Example Signer", "email": "signer@example.invalid", "whatsapp_phone_number": "+15555550100", "government_id": null, "has_accepted_terms": false},
    "field": {"id": "field-id", "name": "Virtual", "type": "virtual", "regex": null, "is_pre_defined": true, "is_active": true, "is_required": false, "is_standard": false, "is_read_only": false, "is_visible": true},
    "display_settings": [], "value": null, "completed": false
  }],
  "summary": {"signer_count": 1, "completed_count": 0, "signers": [{"id": "signer-id", "full_name": "Example Signer", "email": "signer@example.invalid", "whatsapp_phone_number": "+15555550100", "government_id": null, "has_accepted_terms": false, "completed": false}]},
  "signing_urls": [{"signer_id": "signer-id", "url": null, "embedded": false}]
}
```

A read-only member may receive no `signing_urls`. A signer may have no language preference or identity check. In that case
`language` and `identity_verification_status` can be null. A successful
notification can have a null `error_code`. Failed notification history entries use `status: "failed"`,
`failed_at`, `error_code` and `error_message`.

### Certificate roles and delivery options

Each `Recipient` represents one contact. The form accepts up to two distinct
codes from the SDK's `SIGNER_CAPACITIES`. Omission means `Sign`. The native
estimate counts a contact once, before creating or editing any contact.
For example, one person signing as both party and witness sends this quote.

```json
{"method":"virtual","signers":[{"step":1,"verification_method":"Email","notification_methods":["Email"]}]}
```

After confirmation and contact resolution, `assignment_rows` repeats the
same ID with identical step and channel settings. The following example uses
a confirmed zero-credit quote with both optional delivery settings enabled.

```json
{
  "method": "virtual",
  "signers": [
    {"id":"signer-id","step":1,"verification_method":"Email","notification_methods":["Email"],"sign_as":"Party"},
    {"id":"signer-id","step":1,"verification_method":"Email","notification_methods":["Email"],"sign_as":"Witness"}
  ],
  "message": "Please review the agreement.",
  "reminder": "weekly",
  "require_scroll_to_end": true,
  "max_total_credits": 0
}
```

The Assignment response above lists the contact once, with one virtual
item per capacity. One invitation, verification and signature cover both.
Only the capacities endpoint returns the roles. It requires `documents:read`.
Filter by `signer_id` and preserve both rows in order, for example
`[{"signer_id":"signer-id","sign_as":"Party"},{"signer_id":"signer-id","sign_as":"Witness"}]`.
The `Approve` capacity describes a signature on the certificate. It does
not request a separate approval before signing.

`SendOptions` holds the choices of the send form and adds only selected ones.

| Form option | Field | Rules |
| --- | --- | --- |
| Lembretes por e-mail | `reminder` | `daily` or `weekly`. Paid plan and an Email invitation. |
| Exigir rolagem até o fim | `require_scroll_to_end` | Any plan. |
| Exigir imagem da assinatura | `require_signature_image` | Any plan. Certificate signers are exempt. |
| Ocultar os signatários entre si | `hide_signers` | Paid plan. Refused with a `DigitalCertificate` signer. |
| Ocultar também o número | `hide_signer_count` | Requires `hide_signers`. |

The API checks `hide_signers` and `hide_signer_count` when pricing as well, so
they are sent in both requests without changing the price. For example, the
estimate and the creation both add `{"hide_signers":true,"hide_signer_count":true}`.
The assignment then returns each selected key as `true` and omits the others.
The remaining options are sent only on creation. All are fixed afterwards.

With `require_signature_image`, a signer without a stored image receives
`400/SignatureMissing` on the hosted page until they create one. With
`hide_signers`, each signer's certified copy shows only their own signature. The
sender still reads every signer. `require_scroll_to_end` asks the hosted page to collect the signer's
declaration. A missing declaration returns `400/ScrollToEndRequired`.
The desktop never declares scrolling on a signer's behalf.

Paid workspaces can set `reminder` to `daily` or `weekly` at creation. Omit
it to disable automatic reminders. Only Email invitees receive them, up to
five per signer, weekdays from 09:00 to 18:00 São Paulo time. The interval
starts at the invitation or latest reminder. Future reminders use the manual
email rate and can pause for low balance or delivery failures. They stop on
opt-out, signature, closure or expiration. The initial credit ceiling applies
only to creation. Personal plan alerts and workspace notification policies
remain separate from signer invitations.

### Notification history and manual reminders

The notification dialog reads the dedicated history endpoint with
`documents:read` and selects the row by `signer_id`. An example response is

```json
{
  "status": 200,
  "message": "",
  "data": [{
    "signer_id": "signer-id",
    "notification_history": [{
      "event": "signature_request",
      "status": "opened",
      "error_message": null,
      "sent_at": "2026-10-01T12:00:00Z",
      "delivered_at": "2026-10-01T12:00:05Z",
      "opened_at": "2026-10-01T12:30:00Z",
      "failed_at": null
    }, {
      "event": "signature_request",
      "status": "failed",
      "error_code": "NotOnWhatsapp",
      "error_message": "This number is not on WhatsApp.",
      "sent_at": null,
      "delivered_at": null,
      "opened_at": null,
      "failed_at": "2026-09-30T12:00:00Z"
    }]
  }]
}
```

Each entry reports `sent`, `delivered`, `opened` or `failed`. Times can be
null. Mail clients and scanners can trigger opens, and recipients can disable
read receipts. Never infer signature or identity from a delivery event.

The owner can inspect delivery history and explicitly resend. Later steps are
notified only after every signer in the previous step finishes. Biometric
`InReview` and document `pending_identity_review` require an account decision
in the Assinafy application. Biometric evidence and A1/A3 keys remain in the
hosted signing flow; the extension never collects them.

Resend pricing is distinct from assignment pricing:

```json
{
  "total": 0.45,
  "breakdown": [{"code": "NotificationWhatsappResend", "name": "Whatsapp Notification Resend", "cost": 0.45}],
  "credit_balance": 10,
  "has_sufficient_credits": true
}
```

The dialog requires a returned single Email or Whatsapp channel and
`has_sufficient_credits: true`, displays `total`, then
performs the confirmed `PUT` resend. The API rechecks the current balance.
This bodyless request has no credit ceiling. The extension stops for a
completed signer or closed document. A missing or false `is_sent` requires
checking history before another attempt.
The estimate checks neither the deadline nor reminder limits. The document
must still be pending signature and the signer incomplete. Allow at least
two minutes between reminders and at most ten in 24 hours per signer.
Documents in one envelope share the limit with envelope reminders.

Identity preflight checks both CPF check digits and numeric/alphanumeric CNPJ
check digits. The algorithms follow the official
[CPF calculation](https://cdn.tesouro.gov.br/sistemas-internos/apex/producao/sistemas/thot/arquivos/publicacoes/31907_1027694/Protocolo_arrecadacao_DARF.pdf)
and [CNPJ technical manual](https://www.gov.br/receitafederal/pt-br/centrais-de-conteudo/publicacoes/documentos-tecnicos/cnpj/manual-dv-cnpj.pdf).
This validates input syntax, not a person's identity; the hosted flow performs
the verification. Resend refreshes the contact before confirmation and compares
the confirmed email, phone and channel with a final document read before PUT.
Delivery history shows both returned error code and explanation.

### Hosted approval, handoff and replacement

These paid workflows belong to the sender application and hosted signer
page. The LibreOffice form never grants transfer rights or collects a signer
access code. A sender using the SDK can include the following in both the
assignment estimate and creation. Include the confirmed credit ceiling on
creation. The responses are CostEstimate and Assignment as above.

```json
{
  "method":"virtual",
  "signers":[{"id":"signer-id","step":1,"verification_method":"Email","notification_methods":["Email"]}],
  "approvers":[{"id":"reviewer-id","verification_method":"Email"}],
  "allow_handoff":true
}
```

Approvers must be distinct workspace contacts verified by Email or Whatsapp.
At least one signer remains required. All approvals precede step one and a
rejection ends the request. The first three operations below use only the
verified participant's `signer-access-code` query parameter. The remaining
two use the sender's workspace credentials. Responses are unwrapped.

| SDK call and route | Request body | Result |
| --- | --- | --- |
| `signers.workflow` · `GET /signers/workflow` | None | `{"role":"approver","handoff":null}` or a signer with the current transfer scope. |
| `signers.approve` · `POST /signers/approve` | `{}` or `{"scrolled_to_end":true}` after scrolling | Review result. An empty array becomes `{}`. |
| `signers.handoff` · `POST /signers/handoff` | `{"document_ids":["doc"],"full_name":"Example Recipient","email":"next@example.invalid","reason":"New representative"}` | Transfer result. An empty array becomes `{}`. Prior pending links expire. |
| `assignments.preview_replacement` · `GET /documents/{doc}/signers/{signer}/replacement` | None | Object containing ordered pending documents, channels and cost. The guide leaves its members open. |
| `assignments.replace_signer` · `POST /documents/{doc}/signers/{signer}/replacement` | `{"document_ids":["doc"],"signer_id":"replacement-id","reason":"New representative","max_total_credits":0}` | Replacement result. An empty array becomes `{}`. Existing signatures remain. |

Use the latest ordered pending IDs. An eligible verified Email or Whatsapp
signer can transfer once when enabled. Supply the contact channel the
invitation uses, including `whatsapp_phone_number` for Whatsapp. A sender
replacement selects a different existing contact. Both require a reason
of 1–255 characters. A conflict requires a fresh preview and confirmation.
Follow `document_approved`, `approval_rejected`, `signer_handoff` and
`signer_replaced` on the server. Refresh the document in LibreOffice.

## Contract lifecycle management

Contracts belong to existing documents. Upload/signature operations stay
independent: adding terms never uploads another document or creates an
assignment. OAuth uses the existing `documents:read` and `documents:write`
scopes. The account-scoped routes enforce workspace ownership. Reads remain
available when the plan no longer permits writes.

| SDK method | Request relative to `/v1` | Unwrapped return |
| --- | --- | --- |
| `contracts.list(params)` | `GET /accounts/{accountId}/contracts`; query below | `{"data":[DocumentContract],"meta":{"current_page":1,"per_page":20,"total":1,"last_page":1}}`. |
| `contracts.get(document_id)` | `GET /accounts/{accountId}/documents/{documentId}/contract`; no body | DocumentContract with amendments, or DocumentContractAmendment; the workflow maps only `404/NoContractTerms` to `None`. |
| `contracts.update(document_id, payload)` | `PUT /accounts/{accountId}/documents/{documentId}/contract`; partial terms or amendment JSON below | DocumentContract or DocumentContractAmendment. |
| `contracts.related(document_id)` | `GET /accounts/{accountId}/documents/{documentId}/contract/related`; no body | Root DocumentContract with amendments, from any document in the family. |
| `contracts.renew(document_id, payload)` | `POST /accounts/{accountId}/documents/{documentId}/contract/renew`; renewal JSON below | DocumentContract with advanced end date and term. |
| `contracts.terminate(document_id, payload)` | `POST /accounts/{accountId}/documents/{documentId}/contract/terminate`; optional reason/precondition JSON | DocumentContract with `status: terminated`. |

The native list sends `page`, `per-page=20`, `search`, optional `status`,
`sort=-updated_at`, and `expand=document`. The SDK also accepts the API's
`counterparty`, `end_date_from`, `end_date_to`, `ending_within_days`,
`external_system` and `external_id` filters. Status may be a comma-separated
combination of `draft,active,expired,terminated`; sort permits `end_date` or
`updated_at`, with a leading minus for descending. Dates are `YYYY-MM-DD`.
`ending_within_days` is 0–3650, inclusive, by the Brasília calendar day.
Pagination uses the SDK's `X-Pagination-*` response headers.

A full terms request is shown below; in practice send only changed fields:

```json
{
  "status": "active",
  "counterparty_name": "Example Company",
  "counterparty_taxpayer_id": "12.ABC.345/01DE-35",
  "value": 120000.50,
  "currency": "BRL",
  "start_date": "2030-01-01",
  "end_date": "2030-12-31",
  "auto_renew": true,
  "renewal_term_months": 12,
  "notice_period_days": 30,
  "owner_id": "workspace-member-id",
  "metadata": {"department": "Example"},
  "external_references": [{"system": "example-crm", "id": "contract-1"}],
  "updated_at": "2026-10-23T12:00:00Z"
}
```

Omit `updated_at` on the first creation or first link. For existing objects,
native writes always include the timestamp that was read; a concurrent change
returns `409/ContractChanged` without writing anything. Refresh and reconfirm,
never replace the precondition automatically. The API also permits a null
precondition for callers intentionally choosing last-write-wins; the native
flow does not use that option.

Terms response (inside the normal `status/message/data` envelope):

```json
{
  "resource": "document_contract",
  "document_id": "contract-document-id",
  "status": "active",
  "counterparty_name": "Example Company",
  "counterparty_taxpayer_id": "12ABC34501DE35",
  "value": 120000.50,
  "currency": "BRL",
  "start_date": "2030-01-01",
  "end_date": "2030-12-31",
  "auto_renew": true,
  "renewal_term_months": 12,
  "notice_period_days": 30,
  "term": 1,
  "owner_id": "workspace-member-id",
  "metadata": {"department": "Example"},
  "external_references": [{"system": "example-crm", "id": "contract-1"}],
  "amendments": [],
  "created_at": "2026-10-23T12:00:00Z",
  "updated_at": "2026-10-23T12:00:00Z"
}
```

`document` is added with `expand=document`, using the Document schema above;
documents also expose `has_contract`. `amendments` appears on single-contract
and related-family reads. Preserve unknown response fields for API evolution.

All terms are optional on write, but PUT needs at least one attribute. Null
clears a field; `auto_renew: null` resets false and null currency becomes BRL
while value is set. Status cannot be null. `external_references` replaces the
whole list; null or `[]` clears it. The native form leaves owner, metadata and
external references untouched. Values are nonnegative, at most two decimals,
up to 9999999999999.99; dates start at year 1000 and end cannot precede start.
Renewal months are 1–600; notice days 0–3650. Currency has three letters.
The server validates membership, plan, metadata/reference limits, valid
identities and state transitions, returning all applicable field problems.

New terms may use any status; expired requires a past end date and terminated
requires an end date. Existing draft terms may become active; active cannot
return to draft. The lifecycle expires contracts, terminate closes them, and
renew can reopen expired contracts. A terminated contract cannot be renewed.
Cancelled, declined or expired documents cannot acquire new terms or a first
link; their existing terms remain editable.

To link an instrument, update the instrument's document, not the parent:

```json
{
  "parent_document_id": "contract-document-id",
  "relation_type": "amendment",
  "value": 130000,
  "auto_renew": false
}
```

An amendment response includes its own timestamp and delta:

```json
{
  "resource": "document_contract_amendment",
  "document_id": "instrument-document-id",
  "document_name": "Example amendment.pdf",
  "parent_document_id": "contract-document-id",
  "relation_type": "amendment",
  "number": null,
  "status": "pending",
  "document_status": "pending_signature",
  "apply_error": null,
  "currency": "BRL",
  "terms": {"value": 130000, "auto_renew": false},
  "changes": {
    "value": {"from": 120000.50, "to": 130000},
    "auto_renew": {"from": true, "to": false}
  },
  "applied_at": null,
  "created_at": "2026-10-23T12:00:00Z",
  "updated_at": "2026-10-23T12:00:00Z"
}
```

`amendment` changes value, currency, start/end dates, renewal and notice terms,
counterparty or metadata. `renewal` changes only end date and value;
`termination` changes only end date. A pending delta is merged on PUT; null
removes that key instead of clearing the parent's value. For example
`{"auto_renew":null,"updated_at":"2026-10-23T12:00:00Z"}` removes that override.
The native amendment checkbox distinguishes missing, false and true.
`{"parent_document_id":null,"updated_at":"2026-10-23T12:00:00Z"}` unlinks a
pending instrument. Applied instruments are immutable.

Changes apply after certification, in signing order, immediately if eligible
and already signed. The response reports pending/applied state, application
errors and currency independently from the delta. An earlier blocked
instrument holds later ones; a late instrument older than one already applied
stays blocked. The Assinafy hourly process retries eligible changes.

Native renewal sends `{"term":1,"updated_at":"2026-10-23T12:00:00Z"}`. It
advances end date by the configured months, or 12, until it is in the future;
the returned contract has incremented `term`. The API also accepts an explicit
target such as `{"end_date":"2031-12-31","value":125000}`. Omitted value is
preserved; null clears it. Current term or target date prevents duplicate
renewal after an uncertain response. Native termination sends
`{"reason":"Agreement ended","updated_at":"2026-10-23T12:00:00Z"}`; reason
is optional and limited to 500 characters. The returned terms have
`status: terminated`, retaining the document and signatures.

The native editor sends only changed fields, asks for confirmation, and does
not retry network errors. Reads distinguish `NoContractTerms` from an absent
or unauthorized document. `400` errors show every returned `field` and message
(or stable code), `403` explains the permission/plan restriction, and `409`
requires a fresh read. The hourly lifecycle uses Brasília dates for notices,
45/30-day warnings, renewal and expiration, with owner notifications and
`document_contract_*` activities/webhooks. When the plan lapses, lifecycle and
amendments wait; processing catches up when the plan returns. The extension
polls on demand and registers no webhook or background scheduler.

## Confirmation and recovery

1. Export and review the exact PDF bytes locally.
2. Confirm workspace, PDF and recipients before upload.
3. Save the returned document ID, wait for metadata, and estimate cost.
4. Confirm recipients, verification, channel, phone, steps, message, expiration
   and credits before creating the assignment. Send the confirmed `total_credits`
   as `max_total_credits`, including zero. `409/CreditCeilingExceeded` requires
   another estimate and confirmation. Recheck expiration after resolving contacts,
   immediately before assignment creation. Cancel preserves the upload.
5. The three creations repeat once after a network error, with the same
   `Idempotency-Key`. If that also fails, inspect the document before trying
   again. No other write is repeated after a network error. A definite 401 permits one refresh and
   retry, with scopes checked again before the operation.
6. Resume an unassigned upload by reviewing its original PDF and estimating
   again. `unassigned_document` checks for an existing assignment before
   preview, pricing and submission. Never upload a second copy automatically.
7. Download original, certificated, certificate-page, PAdES or bundle to a new
   filename. Existing local files are preserved. Delete requires native user
   confirmation and the API's current `deletable` status. Recheck the assignment
   ID before deletion. For an unsent upload, `unassigned_only=true` also
   checks atomically on the server. A new assignment returns
   `409/DocumentAssigned` and preserves the document. Scheduled sends still
   waiting to run are unassigned and fail if the document is deleted.
   Deleting a document in `pending_signature` or `pending_identity_review`
   cancels the request and notifies the signers and owner.

### Retention managed by workspace owners

The native commands never change retention. OAuth applications cannot
manage these owner settings. Retention applies to finished documents,
including signed copies. It is separate from manual deletion.

| SDK call and HTTP request | Body | Unwrapped result |
| --- | --- | --- |
| `accounts.document_retention` · `GET /accounts/{accountId}/document-retention` | None | `{"period":"P6M"}` |
| `accounts.update_document_retention` · `PUT` on the same route | `{"period":"P6M"}` | `{"period":"P6M"}` |
| `documents.retention` · `GET /documents/{doc}/retention` | None | `{"deletes_on":"2030-01-01","kept":false}` |
| `documents.keep` · `PUT /documents/{doc}/retention/keep` | None | `{"deletes_on":null,"kept":true}` |
| `documents.list_hidden` · `GET /accounts/{accountId}/document-retention/hidden?page=1&per-page=20` | None | Paginated `[{"id":"doc","name":null,"hidden_on":"2030-01-01","erases_on":"2030-01-31"}]` |
| `documents.restore_hidden` · `PUT /accounts/{accountId}/document-retention/hidden/{doc}/restore` | None | `{"deletes_on":null,"kept":true}` for a restored document |

Eligible owners can set `P3M`, `P6M`, `P12M`, `P24M`, `P60M` or explicit
null to disable retention. The announced hiding date is null until notice.
An owner can restore a hidden document before erasure, even after changing
plans. Erasure begins 30 days after hiding. It returns 410 once underway.
A member-deleted document returns 404.

## Envelopes and embedded signing

These API resources are included in SDK 2.12.0. The four native commands manage
individual documents and contracts; envelope management stays in the Assinafy
application. Documents inside envelopes retain their assignments, artifacts and
contract terms. `409/EnvelopeOpen` prevents individual deletion while their
envelope is open; never automatically cancel an envelope to make deletion work.

Envelope paths are `/accounts/{accountId}/envelopes`, relative to `/v1`.
`client.envelopes.list({"page":1,"per_page":20,"search":"Example","status":"open"})`
uses GET and returns `{"data":[Envelope],"meta":{...}}`. `get(id)` returns one
Envelope. `activities(id)` reads its paginated document activity.
`download(id, "original")` returns ZIP bytes; artifact names also include
`certificated`, `certificate-page`, `pades` and `bundle`.

Creation and cost estimation use the same body:

```json
{
  "name": "Example envelope",
  "message": "Please review these documents.",
  "signers": [{"id": "signer-id", "verification_method": "Email", "notification_methods": ["Email"]}],
  "documents": [
    {"id": "document-one", "method": "virtual", "signer_ids": ["signer-id"]},
    {"id": "document-two", "method": "virtual", "signer_ids": ["signer-id"]}
  ]
}
```

`envelopes.estimate_cost(payload)` POSTs to `/estimate-cost` and returns the
CostEstimate shape above without invitations or charges. After confirmation,
`envelopes.create(payload, idempotency_key="NEW-KEY-FOR-THIS-SEND")` POSTs to the
collection; add the estimate's `total_credits` as `max_total_credits` to cap spend.
A successful response has this shape (additional fields are retained):

```json
{
  "resource": "envelope",
  "id": "envelope-id",
  "name": "Example envelope",
  "message": "Please review these documents.",
  "created_at": "2026-11-24T12:00:00Z",
  "team_id": null,
  "documents": [
    {
      "id": "document-one", "position": 1, "name": "Example.pdf",
      "status": "pending_signature", "artifacts": {"original": "ORIGINAL_URL"},
      "signers": [{"id": "signer-id", "full_name": "Example Signer", "email": "signer@example.invalid", "whatsapp_phone_number": null, "completed": false, "signed_at": null}]
    },
    {
      "id": "document-two", "position": 2, "name": "Annex.pdf",
      "status": "pending_signature", "artifacts": {"original": "ORIGINAL_URL"},
      "signers": [{"id": "signer-id", "full_name": "Example Signer", "email": "signer@example.invalid", "whatsapp_phone_number": null, "completed": false, "signed_at": null}]
    }
  ],
  "counts": {"pending_signature": 2},
  "signing_urls": [{"signer_id": "signer-id", "url": "SIGNING_URL", "embedded": false}]
}
```

Use up to 20 ready, unassigned documents and 20 unique workspace signers, with
no steps; each certificate signer must be alone on each of their virtual
documents. Envelope totals allow 2,000 fields and 100 copy receivers. One
invitation covers a signer's documents. Charges count one document and each
notification/biometric check once, but each certificate signature per document.
An envelope signer has one optional `sign_as` for all their documents,
including later additions. The envelope can set `reminder` to `daily` or
`weekly` for grouped email reminders and `allow_handoff` to true for one
transfer of eligible pending documents. Both require a paid plan. Send these
options to the estimate too. Read delivery results on each document.
Use a unique idempotency key per creation. Reusing one identifies the first
creation even if the body changes. `409/IdempotencyKeyInUse` means it is
still in progress.
Signatures and downloads remain per document; signing URLs are credentials.
Creation, estimate and add-document require the Envelopes plan feature.
OAuth reads use `documents:read`, writes `documents:write`.

All documents must share a team or all have no team. Members outside a
document's visibility receive 404. Up to 60 documents can pass through an
envelope over its lifetime, including removed documents. New documents can
only use existing envelope signers. Confirm every operation that notifies
recipients, cancels requests, changes visibility or deletes data.

The following paths start at `/accounts/{accountId}/envelopes/{id}`.
The SDK returns the envelope shown above for each change unless indicated.

| SDK method | HTTP request and body | Effect or result |
| --- | --- | --- |
| `update` | `PATCH` the envelope with `{"name":"New name","message":null,"document_ids":["document-two","document-one"]}` | Sends no invitations. Include every current ID when reordering. |
| `add_document` | `POST /documents` with `{"id":"annex","method":"virtual","signer_ids":["signer-id"],"max_total_credits":0}` | Sends an updated invitation. Only certificate signatures can add a charge. |
| `remove_document` | `DELETE /documents/{documentId}` without a body | Cancels that open document and notifies its recipients. |
| `move_to_team` | `PUT /team` with `{"team_id":"team-id"}` | Moves every document. Only an owner can send `{"team_id":null}` to restore workspace visibility. |
| `estimate_resend_cost` | `POST /signers/{signerId}/estimate-resend-cost` without a body | ResendCostEstimate as above. One reminder covers the envelope. |
| `resend_notification` | `PUT /signers/{signerId}/resend` without a body | `{"is_sent":true,"envelope_id":"envelope-id","signer_id":"signer-id"}`. |
| `cancel` | `PUT /cancel` without a body | `[{"id":"document-one","status":"rejected_by_user","cancelled":true},{"id":"document-two","status":"certificated","cancelled":false}]`. Completed signatures remain. |
| `delete` | `DELETE` the closed envelope without a body | SDK returns `None`. Documents remain available. |

`GET /activities?page=1&per-page=20&sort=-id` returns the usual pagination
headers and an array of activity records such as
`{"id":1,"event":"signer_signed_document","message":"Signed","payload":{},"origin":null,"created_at":"2026-11-24T12:30:00Z","document_id":"document-one","document_name":"Example.pdf"}`.
`GET /download/{artifactName}` returns a ZIP of available files in envelope
order or 404 when none are available. Both requests have no body.

### Embedded signing in a web application

Only an eligible backend can register origins and mint sessions. OAuth
application tokens cannot do either. Keep API keys out of the extension.
Use the workspace's `/accounts/{accountId}/embed-origins` collection.

| SDK method | HTTP request | Unwrapped response |
| --- | --- | --- |
| `accounts.list_embed_origins` | GET collection, no body | Array of origin objects, oldest first. |
| `accounts.add_embed_origin` | POST collection with `{"origin":"https://app.example.invalid"}` | `{"id":"origin-id","origin":"https://app.example.invalid","created_at":"2026-11-24T12:00:00Z"}`. |
| `accounts.update_embed_origin` | PUT `/{originId}` with `{"origin":"https://new.example.invalid"}` | Same object with the replacement origin and original ID. |
| `accounts.delete_embed_origin` | DELETE `/{originId}`, no body | Wire `data: []`, SDK `None`. Removing the last origin prevents new sessions. |

Register up to ten exact origins. Use HTTPS without a path, wildcard, query
or fragment. For each compatible signer, include the following descriptor
in the assignment or envelope request.

```json
{"id":"signer-id","verification_method":"Email","notification_methods":["Email"],"embedded":true}
```

Email and Whatsapp are supported. Certificate and biometric verification
use the hosted flow. The invitation normally carries a code and the signing
URL entry is `{"signer_id":"signer-id","url":null,"embedded":true}`.

Call `assignments.create_embed_session(document_id, assignment_id, signer_id)`
for each opening. It sends a bodyless
`POST /documents/{documentId}/assignments/{assignmentId}/signers/{signerId}/embed-sessions`
and returns `{"url":"SINGLE_USE_URL","expires_at":"2030-01-01T12:05:00Z"}`.
Load that URL in the official Embed SDK on the registered origin within
five minutes. The limit is 30 sessions per signer per hour.
An ineligible signer returns `400/embed_not_enabled_for_signer`.
On 409, check `already_signed`, `document_not_ready`, `document_unavailable`
or `embed_origins_missing` before requesting another session.

The hosted page consumes the URL token once. Its exchange uses
`POST /embed/sessions/{token}/exchange`, no workspace credentials, and
optionally `{"parent_origin":"https://app.example.invalid"}`. The unwrapped
response has this shape.

```json
{
  "document_id": "document-one",
  "signer_id": "signer-id",
  "signer_access_code": "ONE_TIME_ACCESS_CODE",
  "verification_method": "Email",
  "embed_origins": ["https://app.example.invalid"]
}
```

Never log the URL or persist the code in browser storage. A failed exchange
can consume the token. Mint a new session for another opening. Verify the
frame source and origin and confirm the outcome through a document read
or a verified webhook before acting on a browser event.

## Signed webhooks

The desktop extension checks status on demand and does not register an inbound
webhook receiver. It requests no webhook permissions and leaves workspace
webhook settings intact. A server integration can use the bundled SDK's
`webhooks` resource and `WebhookVerifier.verify_delivery()`.

Accounts allow one endpoint, or up to three on paid plans. Use
`list_endpoints`, `create_endpoint`, `get_endpoint`, `update_endpoint` and
`delete_endpoint`; the legacy subscriptions resource addresses only the oldest
endpoint. Creation accepts `url`, `email`, `events`, `name`, `is_active` and
`signing_enabled`. For example:

```json
{
  "url": "https://receiver.example.invalid/assinafy",
  "email": "operator@example.invalid",
  "events": ["document_ready", "signer_signed_document"],
  "name": "Document archive",
  "is_active": true,
  "signing_enabled": true
}
```

The endpoint response contains those fields, `id`, `created_at`, `updated_at`,
and the creation-time `secret` when signing is enabled. Store that secret
securely on the receiving server. An OAuth application cannot read an existing
secret. With `webhooks:write` a server can use `rotate_endpoint_secret_details`
to POST `{"keep_previous":true}` to
`/accounts/{accountId}/webhooks/endpoints/{endpointId}/secret/rotate`.
The SDK returns `{"secret":"NEW_SECRET","previous_secret_expires_at":"2030-01-02T12:00:00Z"}`.
The previous key also signs for 24 hours or until another rotation. Without a
body the old key stops immediately and the response contains only `secret`.
The extension requests no such permission.

Signed deliveries use Standard Webhooks. Verify the unmodified raw body and
the `webhook-id`, `webhook-timestamp`, `webhook-signature` headers with the
endpoint's secret. The signed content is `id.timestamp.body`, using the
base64-decoded key after `whsec_` and HMAC-SHA256; signatures have the
`v1,BASE64` form. The SDK compares in constant time and enforces a five-minute
clock window. The legacy body-only `verify()` does not verify this contract.
Deduplicate by `webhook-id` after verification and before side effects.

The event body has `id`, `event`, `message`, `payload`, `origin`, `created_at`,
`subject`, `object`, `account_id`. Subject/object are polymorphic resources.
Return 2xx after durable acceptance. Connection failures, timeouts, 408,
429 and 5xx can trigger up to six attempts in total, about ten minutes
apart. Other statuses are final. Ten consecutive failures pause that
endpoint. Probes use the oldest missed event after 3, 15 and 60 minutes,
then every six hours. Success resumes delivery in order. Dispatch history
lasts seven days and includes `will_retry`.

## Development and packaging

Build from a clean Python 3.11 virtual environment with PyPI dependencies:
Node.js is also required for the browser callback test; Docker runs the
LibreOffice native checks. CI tests Python 3.11 and 3.15, keeping the package
build on 3.11.

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-oxt.txt
.venv/bin/python -m pip install pytest ruff build
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/python scripts/build_oxt.py
docker build -f scripts/Dockerfile.smoke -t assinafy-libreoffice-smoke .
docker run --rm --init -v "$PWD:/workspace:ro" assinafy-libreoffice-smoke
```

`requirements-oxt.txt` pins the SDK and every runtime dependency to its
universal PyPI wheel hash. Keep the SDK pin in `pyproject.toml` synchronized.
The packager rejects version drift and path, URL or editable installs. Its
explicit allowlist includes application code, public deployment settings, SDK
dependencies and their licenses.

When changing the integration, run the full matching SDK release's tests
against the installed PyPI distribution, with the SDK's `pythonpath` setting
overridden so its source does not replace the installed package. Check the
extension on Python 3.11 and the latest stable Python as well as the real
LibreOffice smoke test. The smoke test covers registration, dispatch, four PDF
exports, native dialogs, signing choices, confirmations and password storage.
It also covers contract search, partial edits, all three instrument types,
amendment renewal overrides, and lifecycle confirmations.

Use runtime environment variables for test credentials and authorized test
contacts. Keep profiles, documents, logs and credentials out of packages and
version control. Native user confirmation is required before notifications or
document deletion. `AGENTS.md` and `CLAUDE.md` are local, ignored guidance.
